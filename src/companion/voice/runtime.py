"""语音运行时：课堂信令代理与每设备控制通道（不直连 ASR）。

边界：
- companion 负责鉴权、会话归属与转发；不终结媒体、不改写 SDP。
- 语音服务只返回文本与 SDP；elder_id 不进入本模块日志。
"""

from __future__ import annotations

import asyncio
import json
import logging
import ssl
import time
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

import websockets
from fastapi import WebSocket
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from companion.contracts.events import CallRequested, CallResponse, SpeechPlayback
from companion.contracts.ports import AuthContext
from companion.voice.turns import TurnRegistry, TurnVerification

LOG = logging.getLogger("companion.voice")

# E13 语音半边：close_device 网络关闭失败的重试参数（指数退避 + 有上限，不无限重试）
_CLOSE_RETRY_MAX = 3
_CLOSE_RETRY_BASE_S = 0.2


class SpeechError(RuntimeError):
    """带稳定错误码的语音域异常，由 DomainPort 映射为 HTTP 状态。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SpeechConfig:
    """语音服务连接参数；由 main.py 从 Settings 构造，测试可直接注入。"""

    signaling_url: str
    internal_token: str
    agent_uid: str = "agent001"
    device_uids: dict[str, str] = field(default_factory=dict)
    tls_insecure: bool = True
    connect_timeout_s: float = 3.0
    request_timeout_s: float = 8.0
    # E10-D 来源核验重试窗口（秒）；登记簿见 companion.voice.turns
    turn_verify_window_s: float = 600.0

    @classmethod
    def from_settings(cls, settings: Any) -> SpeechConfig:
        raw = getattr(settings, "speech_device_uids", "") or ""
        try:
            mapping = json.loads(raw) if raw.strip() else {}
        except ValueError as exc:
            raise SpeechError("SPEECH_CONFIG", "speech_device_uids 不是合法 JSON") from exc
        if not isinstance(mapping, dict):
            raise SpeechError("SPEECH_CONFIG", "speech_device_uids 必须是 JSON 对象")
        return cls(
            signaling_url=settings.speech_signaling_url,
            internal_token=settings.speech_internal_token,
            agent_uid=settings.speech_agent_uid,
            device_uids={str(k): str(v) for k, v in mapping.items()},
            tls_insecure=settings.speech_tls_insecure,
            connect_timeout_s=settings.speech_connect_timeout_ms / 1000,
            request_timeout_s=settings.speech_request_timeout_ms / 1000,
        )


@dataclass
class DeviceChannel:
    """一台设备到课堂信令的一条长连接；HTTP RTC 与 WS 共用。"""

    device_id: str
    uid: str
    binding_version: int | None
    session_id: str
    ws: Any
    trace_id: str = ""
    turn_seq: int = 0
    turn_closed: bool = False
    turn_id: str = ""
    client: WebSocket | None = None
    answer: asyncio.Future[str] | None = None
    reader: asyncio.Task[None] | None = None
    closed: bool = False
    # 已被平板取消的 turn：晚到的 partial/final 一律丢弃，不进入对话
    cancelled: set[str] = field(default_factory=set)
    accepted_health_call: str | None = None
    text_digests: dict[str, tuple[float, bytes]] = field(default_factory=dict)


@dataclass
class BridgeChannel:
    """真人通话的一路信令通道：到 8765 的 WS，login 用 (role, actor_id)。"""

    role: str
    actor_id: str
    room_id: str
    uid: str
    ws: Any
    answer: asyncio.Future[str] | None = None
    reader: asyncio.Task[None] | None = None
    closed: bool = False


class SpeechRuntime:
    """实现 SignalingPort，并提供 RTC 协商与信令代理所需的底层能力。"""

    def __init__(
        self,
        config: SpeechConfig,
        on_transcript: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_playback: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_speaker: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_call_response: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self.config = config
        self.on_transcript = on_transcript
        # 播放回执钩子：骨架阶段只记 Trace，M-02 取证时由上层接走
        self.on_playback = on_playback
        # 声纹判定钩子（U4-B）：8765 回传的内部帧 speaker_match 由读循环拦下后交给它，
        # 内部帧不得透传给平板 Console；未注入时一律按 generic 处理
        self.on_speaker = on_speaker
        # 来电回执钩子（U5）：平板接听/拒绝后把 call.response.v1 回执交给 care 域
        self.on_call_response = on_call_response
        self._channels: dict[str, DeviceChannel] = {}
        self._owners: dict[str, str] = {}
        # E10-D 来源核验登记簿：只记 device/session/turn 状态，不持 elder_id；
        # 成员1 统一可信来源接口经 turn_verifier 只读接入 dialogue/care
        self._turns = TurnRegistry(window_s=config.turn_verify_window_s)
        # 真人通话桥接通道：key=(role, actor_id)，与设备 ASR 通道完全隔离。
        # 一条到 8765 的 WS，每条独立 login（role=device/staff），offer 带 room_id。
        self._bridge_channels: dict[tuple[str, str], Any] = {}
        self._bridge_lock = asyncio.Lock()
        # 真人通话 ICE 候选暂存：浏览器 setLocalDescription 后几毫秒就吐首批 candidate，
        # 而 /rtc/bridge/offer 还要连 8765 并 login 才能建好通道。这段时间到达的
        # candidate 若直接 404 丢弃，对端 ICE 永远配不上（实测护工腿 19 秒后
        # transport_error 掉线）。先存这里，通道建好、发完 offer 后按序补发。
        self._pending_bridge_ice: dict[
            tuple[str, str], list[tuple[str, dict[str, Any], float]]
        ] = {}
        # 护工来电通知 WS：staff_id → WebSocket。真人通话用，与设备通道隔离。
        self._staff_sockets: dict[str, Any] = {}
        # 长者端通话事件 WS：elder_id → WebSocket。护工挂断/拒接/无人接听时
        # 由 care 域推 call.response.v1 / call.ended.v1，长者端据此给提示，
        # 不再靠 WebRTC 连接状态慢慢超时（实测对端断开要十几秒才感知）。
        self._elder_sockets: dict[str, Any] = {}
        # G3：每设备最后一条未终态来电（call.requested.v1 信封）。
        # 响铃中断线重连后按原 call_id 回放；回执/过期/换绑/撤销时清除。
        self._pending_calls: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        # E13：后台重试任务句柄；aclose 时统一取消，避免遗留任务在关闭后访问已释放资源
        self._close_retries: set[asyncio.Task[None]] = set()
        self._closed = False

    @property
    def turn_verifier(self) -> TurnRegistry:
        """E10-D 只读核验登记簿出口：成员1 统一可信来源接口据此接 dialogue/care。"""
        return self._turns

    def verify_turn(
        self, device_id: str, turn_id: str, session_id: str | None = None
    ) -> TurnVerification:
        """核验 source_event_id 的语音来源六要素；不做授权、不返回 elder_id。"""
        return self._turns.verify(device_id, turn_id, session_id)

    # ---------- 连接与会话 ----------

    def _ssl(self, url: str) -> ssl.SSLContext | None:
        if url.startswith("ws://"):
            return None
        ctx = ssl.create_default_context()
        if self.config.tls_insecure:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    async def _connect(self, url: str) -> Any:
        headers = {"Authorization": f"Bearer {self.config.internal_token}"}
        last: Exception | None = None
        # 8765 掉线后 companion 侧看门狗会在几秒内把它拉回来；这里短重试
        # 覆盖"刚好撞上重启窗口"的情况，避免一通电话直接失败。
        for attempt in range(3):
            try:
                return await asyncio.wait_for(
                    websockets.connect(
                        url,
                        ssl=self._ssl(url),
                        additional_headers=headers,
                        open_timeout=self.config.connect_timeout_s,
                    ),
                    timeout=self.config.connect_timeout_s,
                )
            except (OSError, TimeoutError, ValueError) as exc:
                last = exc
                if attempt < 2:
                    await asyncio.sleep(0.5 * (attempt + 1))
        raise SpeechError("SPEECH_UNAVAILABLE", f"语音服务不可用：{last}") from last

    async def _login(self, ws: Any, uid: str) -> None:
        await ws.send(json.dumps({"type": "login", "device_code": uid}))
        deadline = time.monotonic() + self.config.connect_timeout_s
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except TimeoutError as exc:
                raise SpeechError("SPEECH_UNAVAILABLE", "课堂信令登录超时") from exc
            msg = json.loads(raw)
            if msg.get("type") == "login_ok":
                return
            if msg.get("type") == "error":
                raise SpeechError("SPEECH_LOGIN", f"课堂拒绝登录：{msg.get('reason')}")
        raise SpeechError("SPEECH_UNAVAILABLE", "课堂信令登录超时")

    async def probe(self) -> bool:
        """启动时探测 8765 是否可用。失败打日志但不阻塞 companion 启动。

        仅做 TCP+TLS 连接 + 关闭，不发 login 消息（避免污染上游会话表）。
        每次浏览器连进来还是会走正式的 _ensure_channel → login，这里只是
        让 companion 启动时就能把 8765/TLS/token 错配暴露出来，而不是等用户
        打开 pad 才发 banner 卡住"正在连接语音..."。
        """
        t0 = time.monotonic()
        try:
            ws = await self._connect(self.config.signaling_url)
            await ws.close()
            dt_ms = int((time.monotonic() - t0) * 1000)
            LOG.info(
                "语音探测 OK → %s (%dms)",
                self.config.signaling_url,
                dt_ms,
            )
            return True
        except SpeechError as exc:
            dt_ms = int((time.monotonic() - t0) * 1000)
            LOG.warning(
                "语音探测 FAILED → %s (%dms) code=%s msg=%s",
                self.config.signaling_url,
                dt_ms,
                exc.code,
                exc.message,
            )
            return False
        except Exception as exc:
            dt_ms = int((time.monotonic() - t0) * 1000)
            LOG.warning(
                "语音探测 FAILED → %s (%dms) type=%s msg=%s",
                self.config.signaling_url,
                dt_ms,
                type(exc).__name__,
                exc,
            )
            return False

    def uid_for(self, device_id: str) -> str:
        return self.config.device_uids.get(device_id, device_id)

    async def _ensure_channel(self, device_id: str, binding_version: int | None) -> DeviceChannel:
        async with self._lock:
            if self._closed:
                raise SpeechError("SPEECH_UNAVAILABLE", "语音运行时已关闭")
            current = self._channels.get(device_id)
            if current and not current.closed:
                if current.binding_version == binding_version:
                    return current
                # 换绑：旧长者的未决来电不能回放给新绑定的人
                self._pending_calls.pop(device_id, None)
                await self._close_channel(current, "binding_changed")
            uid = self.uid_for(device_id)
            ws = await self._connect(self.config.signaling_url)
            await self._login(ws, uid)
            channel = DeviceChannel(
                device_id=device_id,
                uid=uid,
                binding_version=binding_version,
                session_id=f"sess_{uuid.uuid4().hex[:12]}",
                ws=ws,
            )
            channel.trace_id = f"trace_{channel.session_id}"
            channel.reader = asyncio.create_task(self._read(channel))
            self._channels[device_id] = channel
            return channel

    async def _read(self, channel: DeviceChannel) -> None:
        """读上游帧：应答 future、转写归一、按需透传控制帧。"""
        try:
            async for raw in channel.ws:
                msg = json.loads(raw)
                if msg.get("type") == "answer" and channel.answer and not channel.answer.done():
                    channel.answer.set_result(str(msg.get("sdp") or ""))
                if msg.get("type") == "error" and channel.answer and not channel.answer.done():
                    channel.answer.set_exception(self._classify_error(msg))
                # 声纹比对结果只在 companion 内部消费，绝不下发平板
                if msg.get("type") == "speaker_match":
                    await self._handle_speaker_match(channel, msg)
                    continue
                # 转写帧已归一为项目契约事件下发，不再透传上游原始帧
                if await self._emit_transcript(channel, msg):
                    continue
                # answer 已通过 HTTP 响应返回；candidate/error 仍需透传给平板
                if channel.client is not None and msg.get("type") != "answer":
                    with suppress(RuntimeError):
                        await channel.client.send_text(raw)
        except Exception as exc:
            if channel.answer and not channel.answer.done():
                channel.answer.set_exception(SpeechError("SPEECH_UNAVAILABLE", "课堂信令连接断开"))
            # 4001 = 被同设备新连接顶替（8765 专用码）：不是网络故障，
            # 用同码关平板让前端停止自动重连，避免两个 companion 互顶乒乓
            replaced = isinstance(exc, websockets.ConnectionClosed) and (
                (exc.rcvd is not None and exc.rcvd.code == 4001)
                or (exc.sent is not None and exc.sent.code == 4001)
            )
            if replaced:
                LOG.warning(
                    "语音通道被同设备新连接顶替（4001），停止本通道 device=%s session=%s",
                    channel.device_id,
                    channel.session_id,
                )
            if channel.client is not None:
                with suppress(RuntimeError):
                    await channel.client.close(code=4001 if replaced else 1011)
        finally:
            channel.closed = True
            self._owners.pop(channel.session_id, None)

    @staticmethod
    def _classify_error(msg: dict[str, Any]) -> SpeechError:
        """保留课堂 reason 语义，避免前端把忙线/离线都看成“请求无效”。"""
        reason = str(msg.get("reason") or "error")
        code = {
            "busy": "RTC_BUSY",
            "offline": "SPEECH_UNAVAILABLE",
            "agent_offline": "SPEECH_UNAVAILABLE",
            "unknown_device": "SPEECH_LOGIN",
        }.get(reason, "RTC_NEGOTIATION")
        return SpeechError(code, f"课堂信令错误：{reason}")

    def session_for_text(
        self, device_id: str, binding_version: int | None, turn_id: str, text: str
    ) -> str | None:
        """Bind the relayed text to the current channel. TurnVerifier decides writability."""
        channel = self._channels.get(device_id)
        if not channel or channel.closed or channel.binding_version != binding_version:
            return None
        entry = channel.text_digests.get(turn_id)
        if not entry or entry[1] != sha256(text.strip().encode()).digest():
            return None
        return channel.session_id

    def verify_health_call(self, device_id: str, binding_version: int | None, source: str) -> bool:
        channel = self._channels.get(device_id)
        return (
            channel is not None
            and not channel.closed
            and channel.binding_version == binding_version
            and channel.accepted_health_call == source
        )

    async def _emit_transcript(self, channel: DeviceChannel, msg: dict[str, Any]) -> bool:
        """把上游 call_text 归一为 speech.transcript.v1 并下发平板。

        partial 只更新界面，不产生写操作；final 才允许消费方写库。
        返回 True 表示该帧已作为项目契约事件下发，调用方不再透传原始帧。
        """
        if msg.get("type") != "call_text":
            return False
        kind = str(msg.get("kind") or "")
        if kind not in ("asr_partial", "asr_final"):
            return False
        # partial 开启新的一句；final 复用当前句的 turn_id，然后关闭该句。
        if kind == "asr_partial":
            if channel.turn_closed or not channel.turn_id:
                channel.turn_seq += 1
                channel.turn_id = f"{channel.session_id}-{channel.turn_seq}"
                channel.turn_closed = False
        else:
            if channel.turn_closed or not channel.turn_id:
                channel.turn_seq += 1
                channel.turn_id = f"{channel.session_id}-{channel.turn_seq}"
            channel.turn_closed = True
        # E10-D：签发/定稿事实入核验登记簿（不持 elder_id）
        self._turns.open(channel.device_id, channel.session_id, channel.turn_id)
        if kind == "asr_final":
            self._turns.finalize(channel.device_id, channel.session_id, channel.turn_id)
        # 已取消的 turn 不再下发，也不进入对话（契约 §7.2 第 6 条）
        if channel.turn_id in channel.cancelled:
            self._turns.cancel(channel.device_id, channel.session_id, channel.turn_id)
            return True
        text = str(msg.get("text") or "").strip()
        if kind == "asr_final" and text:
            now = time.monotonic()
            while channel.text_digests:
                oldest = next(iter(channel.text_digests))
                if now - channel.text_digests[oldest][0] <= self.config.turn_verify_window_s:
                    break
                del channel.text_digests[oldest]
            channel.text_digests[channel.turn_id] = now, sha256(text.encode()).digest()
        event = {
            "event_id": f"evt_{uuid.uuid4().hex[:16]}",
            "event_type": "speech.transcript.v1",
            "version": 1,
            "occurred_at": datetime.now(UTC).isoformat(),
            "trace_id": channel.trace_id,
            "payload": {
                "turn_id": channel.turn_id,
                "kind": "partial" if kind == "asr_partial" else "final",
                "text": str(msg.get("text") or ""),
                "confidence": None,
            },
        }
        if channel.client is not None:
            with suppress(RuntimeError):
                await channel.client.send_text(json.dumps(event, ensure_ascii=False))
        if self.on_transcript is not None:
            # 业务回调失败不应打断读循环，否则一条日志就能拖死整条会话
            with suppress(Exception):
                await self.on_transcript(event)
        return True

    async def _handle_speaker_match(self, channel: DeviceChannel, msg: dict[str, Any]) -> None:
        """8765 的内部帧：只交给注入的 on_speaker，绝不下发平板。

        四档判定与待提升结论由 platform 侧完成；这里只传 device_id、token 与分数，
        elder_id 不进入本模块。
        """
        if str(msg.get("session_id") or "") != channel.session_id:
            return
        token = msg.get("candidate_token")
        similarity = msg.get("similarity")
        if not isinstance(token, str) or isinstance(similarity, bool):
            return
        if not isinstance(similarity, (int, float)):
            return
        if self.on_speaker is None:
            return
        LOG.info(
            "声纹内部帧 token=%s score=%.4f session=%s",
            token[:8],
            float(similarity),
            channel.session_id,
        )
        frame = {
            "device_id": channel.device_id,
            "session_id": channel.session_id,
            "candidate_token": token,
            "similarity": float(similarity),
            "model_version": str(msg.get("model_version") or "unknown"),
        }
        with suppress(Exception):
            await self.on_speaker(frame)

    # ---------- RTC ----------

    async def offer(
        self, device_id: str, binding_version: int | None, sdp: str, session_id: str | None
    ) -> tuple[str, str]:
        channel = await self._ensure_channel(device_id, binding_version)
        if session_id and session_id != channel.session_id:
            owner = self._owners.get(session_id)
            if owner and owner != device_id:
                raise SpeechError("SESSION_FORBIDDEN", "会话不属于当前设备")
        if channel.answer is not None and not channel.answer.done():
            raise SpeechError("RTC_BUSY", "该设备已有待完成的协商")
        channel.answer = asyncio.get_running_loop().create_future()
        self._owners[channel.session_id] = device_id
        await channel.ws.send(
            json.dumps({"type": "invite", "from": channel.uid, "to": self.config.agent_uid})
        )
        await channel.ws.send(
            json.dumps(
                {
                    "type": "offer",
                    "from": channel.uid,
                    "to": self.config.agent_uid,
                    "device_id": channel.uid,
                    "sdp": sdp,
                }
            )
        )
        try:
            answer = await asyncio.wait_for(channel.answer, timeout=self.config.request_timeout_s)
        except TimeoutError as exc:
            raise SpeechError("RTC_TIMEOUT", "课堂 8 秒内未返回 answer") from exc
        finally:
            channel.answer = None
        return channel.session_id, answer

    async def ice(self, device_id: str, session_id: str, candidate: dict[str, Any]) -> None:
        channel = self._channels.get(device_id)
        if channel is None or channel.closed or channel.session_id != session_id:
            raise SpeechError("SESSION_NOT_FOUND", "会话不存在或已结束")
        await channel.ws.send(
            json.dumps(
                {
                    "type": "candidate",
                    "from": channel.uid,
                    "to": self.config.agent_uid,
                    "candidate": candidate,
                }
            )
        )

    async def close(self, device_id: str, session_id: str) -> bool:
        channel = self._channels.get(device_id)
        if channel is None or channel.session_id != session_id:
            if self._owners.get(session_id) not in (None, device_id):
                raise SpeechError("SESSION_FORBIDDEN", "会话不属于当前设备")
            return True  # 幂等：目标状态已达成
        await self._close_channel(channel, "closed")
        return True

    def _detach_channel(self, channel: DeviceChannel) -> None:
        """同步摘除注册表并取消读循环：不 await、不抛异常。

        撤销/换绑的“立即失效”靠这一步达成——调用方返回时通道已从路由表移除，
        即使后续网络关闭失败，旧会话也不会再被 _ensure_channel 命中。
        """
        if channel.closed:
            return
        channel.closed = True
        self._channels.pop(channel.device_id, None)
        self._owners.pop(channel.session_id, None)
        if channel.reader is not None:
            channel.reader.cancel()

    async def _close_channel(self, channel: DeviceChannel, reason: str) -> None:
        """完整关闭：同步摘除 + 尽力发 hangup + 网络资源释放。

        供在线关闭路径（close/serve/aclose）调用；hangup 必须 await 后再关 ws，
        否则连接先断会导致通知丢失。
        """
        if channel.closed:
            return
        self._detach_channel(channel)
        with suppress(Exception):
            await channel.ws.send(
                json.dumps({"type": "hangup", "from": channel.uid, "to": self.config.agent_uid})
            )
        await channel.ws.close()
        if channel.client is not None:
            with suppress(RuntimeError):
                await channel.client.close(code=1000)

    async def _close_channel_with_retry(self, channel: DeviceChannel, reason: str) -> None:
        """E13 撤销路径的网络关闭：失败按指数退避重试，耗尽则落 ERROR 日志（不静默吞）。

        通道已由 _detach_channel 同步摘除（channel.closed 已为 True），本方法只负责
        尽力发 hangup 并把上游 WebSocket 真正关掉，避免连接泄漏。它运行在后台
        任务里，任何异常都不会冒泡到 bind_device 业务请求。此处不可再检查
        channel.closed，否则会把自己短路掉。
        """
        with suppress(Exception):
            await channel.ws.send(
                json.dumps({"type": "hangup", "from": channel.uid, "to": self.config.agent_uid})
            )
        last_error: BaseException | None = None
        for attempt in range(1, _CLOSE_RETRY_MAX + 1):
            try:
                await channel.ws.close()
                if channel.client is not None:
                    with suppress(RuntimeError):
                        await channel.client.close(code=1000)
                return
            except Exception as exc:
                last_error = exc
                if attempt < _CLOSE_RETRY_MAX:
                    delay = _CLOSE_RETRY_BASE_S * (2 ** (attempt - 1))
                    LOG.warning(
                        "E13 close_device 关闭失败，%s 后重试 %d/%d: device=%s reason=%s err=%s",
                        f"{delay:.2f}s",
                        attempt,
                        _CLOSE_RETRY_MAX,
                        channel.device_id,
                        reason,
                        exc,
                    )
                    await asyncio.sleep(delay)
        LOG.error(
            "E13 close_device 网络关闭重试耗尽，放弃关闭连接: device=%s reason=%s err=%s",
            channel.device_id,
            reason,
            last_error,
        )

    async def close_device(self, device_id: str, reason: str = "binding_revoked") -> None:
        """E13 撤销/换绑回调：同步摘除通道（立即失效），网络关闭转后台重试。

        不抛异常——bind_device 已提交数据库，不能因语音关闭失败而让业务请求 500。
        """
        # 撤销即失效：未决来电一并清除，不能回放给撤销后的设备
        self._pending_calls.pop(device_id, None)
        channel = self._channels.get(device_id)
        if channel is None:
            return
        self._detach_channel(channel)
        task = asyncio.create_task(
            self._close_channel_with_retry(channel, reason),
            name=f"e13-close-{device_id}",
        )
        self._close_retries.add(task)
        task.add_done_callback(self._close_retries.discard)

    # ---------- 主动推送（U5 来电） ----------

    @staticmethod
    def _call_expired(event: dict[str, Any]) -> bool:
        """G4：expires_at 已过的来电不再下发。解析失败按未过期处理（fail-open）。"""
        raw = (event.get("payload") or {}).get("expires_at")
        if not raw:
            return False
        try:
            expires = datetime.fromisoformat(str(raw))
        except ValueError:
            return False
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        return datetime.now(UTC) >= expires

    async def push_event(self, device_id: str, event: dict[str, Any]) -> bool:
        """把服务端事件（call.requested.v1 等）推到在线平板。

        离线返回 False，由上层（care 调度器）决定是否转工单或重试。
        推送到平板的事件走既有 WS，event_type 必须在 contracts/events.py 里。
        """
        channel = self._channels.get(device_id)
        if channel is None or channel.client is None:
            LOG.info(
                "push_event 跳过——设备离线 device=%s event_type=%s",
                device_id,
                event.get("event_type"),
            )
            return False
        is_call = event.get("event_type") == "call.requested.v1"
        if is_call and self._call_expired(event):
            # G4：过期不下发、不记未决。care 调度侧自身有 expires_at 闸门，
            # 返回 False 不会造成无限重发。
            LOG.info(
                "push_event 丢弃已过期来电 device=%s call_id=%s",
                device_id,
                (event.get("payload") or {}).get("call_id"),
            )
            return False
        try:
            await channel.client.send_text(json.dumps(event, ensure_ascii=False))
            if is_call:
                # G3：记住未决来电，重连后回放；同设备新来电覆盖旧的（旧尝试已失效）
                self._pending_calls[device_id] = event
            LOG.info("push_event 成功 device=%s event_type=%s", device_id, event.get("event_type"))
            return True
        except Exception:
            LOG.warning(
                "push_event 失败 device=%s event_type=%s",
                device_id,
                event.get("event_type"),
                exc_info=True,
            )
            return False

    # ---------- WebSocket 代理 ----------

    async def serve(
        self,
        socket: WebSocket,
        actor: AuthContext,
        *,
        candidates: list[dict[str, str]] | None = None,
    ) -> None:
        if actor.device_id is None:
            await socket.close(code=1008)
            return
        await socket.accept()
        try:
            channel = await self._ensure_channel(actor.device_id, actor.binding_version)
        except SpeechError:
            await socket.close(code=1013)
            return
        channel.client = socket
        if candidates:
            # 候选只在 companion 与语音服务之间流动：平板拿不到 token 与 ref
            with suppress(Exception):
                await channel.ws.send(
                    json.dumps(
                        {
                            "type": "candidates",
                            "device_id": channel.device_id,
                            "session_id": channel.session_id,
                            "candidates": candidates,
                        }
                    )
                )
        # G3：响铃中断线重连——回放未决来电（原 call_id 不变，平板按台账幂等）。
        # 已过期则清除不再回放；终态回执早已清掉未决，不会重响。
        pending = self._pending_calls.get(actor.device_id)
        if pending is not None:
            if self._call_expired(pending):
                self._pending_calls.pop(actor.device_id, None)
                LOG.info(
                    "未决来电已过期，重连不再回放 device=%s call_id=%s",
                    actor.device_id,
                    (pending.get("payload") or {}).get("call_id"),
                )
            else:
                with suppress(Exception):
                    await socket.send_text(json.dumps(pending, ensure_ascii=False))
                LOG.info(
                    "重连回放未决来电 device=%s call_id=%s",
                    actor.device_id,
                    (pending.get("payload") or {}).get("call_id"),
                )
        try:
            while True:
                text = await socket.receive_text()
                # 播放回执由 companion 就地处理；stopped 取消就地消费后还需透传上游
                # （8765 据此回睡），interrupted 不透传（对话继续，不能回睡）
                if await self._handle_client_event(channel, text):
                    continue
                await channel.ws.send(text)
        except WebSocketDisconnect:
            pass
        finally:
            channel.client = None
            await self._close_channel(channel, "client_disconnected")

    async def _handle_client_event(self, channel: DeviceChannel, text: str) -> bool:
        """处理平板上报的控制事件；返回 True 表示已消费。

        stopped 取消在就地消费之外透传上游一次（触发 8765 回睡）；
        其余事件（播放回执、interrupted 取消）不透传。
        """
        try:
            event = json.loads(text)
        except ValueError:
            return False
        if not isinstance(event, dict):
            return False
        event_type = event.get("event_type")
        payload = event.get("payload")
        if not isinstance(payload, dict):
            payload = {}
        if event_type == "speech.cancel.v1":
            turn_id = str(payload.get("turn_id") or "")
            asr_turn_id = str(payload.get("asr_turn_id") or "")
            cancelled_ids = set()
            if turn_id:
                cancelled_ids.add(turn_id)
            if asr_turn_id:
                cancelled_ids.add(asr_turn_id)
            for tid in cancelled_ids:
                channel.cancelled.add(tid)
                self._turns.cancel(channel.device_id, channel.session_id, tid)
            LOG.info(
                "收到取消 turn_id=%s asr_turn_id=%s reason=%s session=%s",
                turn_id,
                asr_turn_id or "(无)",
                payload.get("reason"),
                channel.session_id,
            )
            if payload.get("reason") == "stopped":
                # F1 修复：stopped 必须通知 8765 回睡（待机音频只进 KWS）。
                # 此前就地消费不透传，代理路径回睡分支不可达→唤醒后门常开。
                # interrupted 是「新回答替换旧回答」，对话继续，不透传。
                try:
                    await channel.ws.send(text)
                except Exception:
                    LOG.warning("stopped 取消透传上游失败 session=%s", channel.session_id)
            return True
        if event_type == "speech.playback.v1":
            try:
                SpeechPlayback.model_validate(event)
            except ValidationError:
                LOG.warning("播放回执不符合契约，已丢弃 session=%s", channel.session_id)
                return True
            LOG.info(
                "播放回执 turn_id=%s played_ms=%s completed=%s session=%s",
                payload.get("turn_id"),
                payload.get("played_ms"),
                payload.get("completed"),
                channel.session_id,
            )
            if self.on_playback is not None:
                with suppress(Exception):
                    await self.on_playback(event)
            return True
        if event_type == "call.response.v1":
            try:
                CallResponse.model_validate(event)
            except ValidationError:
                LOG.warning("来电回执不符合契约，已丢弃 session=%s", channel.session_id)
                return True
            # G3：回执即终态——只清 call_id 匹配的那条未决，
            # 迟到的旧回执不能误清新一轮来电
            pending = self._pending_calls.get(channel.device_id)
            if pending is not None and (pending.get("payload") or {}).get("call_id") == payload.get(
                "call_id"
            ):
                self._pending_calls.pop(channel.device_id, None)
                # Only an acknowledged, server-issued call on this binding can source a record.
                with suppress(ValidationError):
                    call = CallRequested.model_validate(pending).payload
                    if (
                        call.purpose == "health"
                        and call.device_id == channel.device_id
                        and payload.get("status") == "accepted"
                        and not self._call_expired(pending)
                    ):
                        channel.accepted_health_call = call.call_id
            LOG.info(
                "来电回执 call_id=%s status=%s device_id=%s",
                payload.get("call_id"),
                payload.get("status"),
                channel.device_id,
            )
            if self.on_call_response is not None:
                with suppress(Exception):
                    await self.on_call_response(event)
            return True
        return False

    # ---------- 真人通话桥接（human_staff） ----------

    def online_staff_ids(self) -> list[str]:
        return list(self._staff_sockets)

    def attach_staff_socket(self, staff_id: str, socket: Any) -> None:
        self._staff_sockets[staff_id] = socket

    def detach_staff_socket(self, staff_id: str, socket: Any) -> None:
        if self._staff_sockets.get(staff_id) is socket:
            self._staff_sockets.pop(staff_id, None)

    async def push_staff_event(self, staff_id: str, event: dict[str, Any]) -> bool:
        """把真人通话来电推给在线护工；离线返回 False 由 care 侧决定转单。"""
        socket = self._staff_sockets.get(staff_id)
        if socket is None:
            LOG.info("护工来电跳过——staff 离线 staff_id=%s", staff_id)
            return False
        with suppress(Exception):
            await socket.send_text(json.dumps(event, ensure_ascii=False))
            LOG.info("护工来电推送成功 staff_id=%s event=%s", staff_id, event.get("event_type"))
            return True
        LOG.warning("护工来电推送失败 staff_id=%s", staff_id)
        return False

    def attach_elder_socket(self, elder_id: str, socket: Any) -> None:
        self._elder_sockets[elder_id] = socket

    def detach_elder_socket(self, elder_id: str, socket: Any) -> None:
        if self._elder_sockets.get(elder_id) is socket:
            self._elder_sockets.pop(elder_id, None)

    async def push_elder_event(self, elder_id: str, event: dict[str, Any]) -> bool:
        """把通话状态（护工已接听/拒接/挂断）推给长者端；离线返回 False。"""
        socket = self._elder_sockets.get(elder_id)
        if socket is None:
            LOG.info("长者通话事件跳过——平板未连 elder_id=%s", elder_id)
            return False
        with suppress(Exception):
            await socket.send_text(json.dumps(event, ensure_ascii=False))
            LOG.info("长者通话事件推送成功 elder_id=%s event=%s", elder_id, event.get("event_type"))
            return True
        LOG.warning("长者通话事件推送失败 elder_id=%s", elder_id)
        return False

    async def close_bridge_room(self, room_id: str) -> int:
        """按 room_id 关掉该房间的全部桥接通道（长者腿 + 护工腿）。

        通话终态由服务端统一收口：8765 收到 hangup 会销毁房间，对端浏览器的
        RTCPeerConnection 立刻断开，前端据此提示"对方已挂断"，不必等 ICE 超时。
        返回关掉的通道数。
        """
        closed = 0
        async with self._bridge_lock:
            for key, channel in list(self._bridge_channels.items()):
                if channel.room_id != room_id:
                    continue
                self._bridge_channels.pop(key, None)
                self._pending_bridge_ice.pop(key, None)
                await self._close_bridge_channel(channel)
                closed += 1
        if closed:
            LOG.info("桥接房间服务端收口 room=%s closed=%d", room_id, closed)
        return closed

    async def _bridge_login(self, ws: Any, uid: str, role: str) -> None:
        await ws.send(json.dumps({"type": "login", "device_code": uid, "role": role}))
        deadline = time.monotonic() + self.config.connect_timeout_s
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            except TimeoutError as exc:
                raise SpeechError("SPEECH_UNAVAILABLE", "课堂信令登录超时") from exc
            msg = json.loads(raw)
            if msg.get("type") == "login_ok":
                return
            if msg.get("type") == "error":
                raise SpeechError("SPEECH_LOGIN", f"课堂拒绝登录：{msg.get('reason')}")
        raise SpeechError("SPEECH_LOGIN", "课堂信令登录超时")

    async def _bridge_read(self, channel: BridgeChannel) -> None:
        """读 8765 的 answer/candidate：answer 回填 future，candidate 透传给前端。"""
        try:
            async for raw in channel.ws:
                msg = json.loads(raw)
                if msg.get("type") == "answer" and channel.answer and not channel.answer.done():
                    channel.answer.set_result(str(msg.get("sdp") or ""))
                    continue
                if msg.get("type") == "error" and channel.answer and not channel.answer.done():
                    channel.answer.set_exception(self._classify_error(msg))
                    continue
                # 真人通话没有业务回执钩子：candidate 等控制帧原样透传给前端 WS（若有）
        except Exception:
            if channel.answer and not channel.answer.done():
                channel.answer.set_exception(SpeechError("SPEECH_UNAVAILABLE", "课堂信令连接断开"))
        finally:
            channel.closed = True

    async def bridge_offer(self, role: str, actor_id: str, room_id: str, sdp: str) -> str:
        """把真人通话 offer 转到 8765；8765 按 room_id 建桥接 leg，不接 ASR。"""
        if role not in ("device", "staff"):
            raise SpeechError("SPEECH_FORBIDDEN", "真人通话仅支持 device/staff 角色")
        key = (role, actor_id)
        async with self._bridge_lock:
            if self._closed:
                raise SpeechError("SPEECH_UNAVAILABLE", "语音运行时已关闭")
            channel = self._bridge_channels.get(key)
            if channel is not None and not channel.closed and channel.room_id != room_id:
                # 上一通没走 /rtc/bridge/close（前端漏调、崩溃、刷新页面）时旧房间会残留。
                # 这里主动收掉旧通道再建新的，避免第二通被"同一身份在两房间"拒绝。
                LOG.info(
                    "桥接身份换房，先清理旧通道 role=%s actor=%s old=%s new=%s",
                    role,
                    actor_id,
                    channel.room_id,
                    room_id,
                )
                self._bridge_channels.pop(key, None)
                await self._close_bridge_channel(channel)
                channel = None
            if channel is None or channel.closed:
                uid = f"{role}-{actor_id}"
                ws = await self._connect(self.config.signaling_url)
                await self._bridge_login(ws, uid, role)
                channel = BridgeChannel(
                    role=role, actor_id=actor_id, room_id=room_id, uid=uid, ws=ws
                )
                channel.reader = asyncio.create_task(self._bridge_read(channel))
                self._bridge_channels[key] = channel
        if channel.answer is not None and not channel.answer.done():
            raise SpeechError("RTC_BUSY", "该身份已有待完成的协商")
        channel.answer = asyncio.get_running_loop().create_future()
        await channel.ws.send(
            json.dumps(
                {
                    "type": "offer",
                    "from": channel.uid,
                    "to": room_id,
                    "room_id": room_id,
                    "role": role,
                    "sdp": sdp,
                }
            )
        )
        try:
            # 补发 offer 在途期间暂存的 candidate。必须排在 offer 之后：
            # 8765 按到达顺序处理，offer 处理完才把 bridge 赋值，提前到的会被丢弃。
            await self._flush_bridge_ice(key, room_id, channel)
            return await asyncio.wait_for(channel.answer, timeout=self.config.request_timeout_s)
        except TimeoutError as exc:
            raise SpeechError("RTC_TIMEOUT", "课堂 8 秒内未返回 answer") from exc
        finally:
            channel.answer = None

    async def bridge_ice(
        self, role: str, actor_id: str, room_id: str, candidate: dict[str, Any]
    ) -> None:
        key = (role, actor_id)
        channel = self._bridge_channels.get(key)
        if channel is None or channel.closed:
            # 通道还没建好（offer 在途）：暂存，等 bridge_offer 建好后补发。
            # 不能直接 404——首批 candidate 丢了 ICE 就永远配不上对端。
            self._stash_bridge_ice(key, room_id, candidate)
            return
        if channel.room_id != room_id:
            raise SpeechError("SESSION_NOT_FOUND", "通话房间不存在或已结束")
        await channel.ws.send(
            json.dumps(
                {
                    "type": "candidate",
                    "from": channel.uid,
                    "to": room_id,
                    "candidate": candidate,
                }
            )
        )

    def _stash_bridge_ice(
        self, key: tuple[str, str], room_id: str, candidate: dict[str, Any]
    ) -> None:
        """offer 尚未建好通道时先存 candidate；每身份最多留 16 条，避免无人接听时堆积。"""
        bucket = self._pending_bridge_ice.setdefault(key, [])
        bucket.append((room_id, candidate, asyncio.get_running_loop().time()))
        if len(bucket) > 16:
            del bucket[: len(bucket) - 16]

    async def _flush_bridge_ice(
        self, key: tuple[str, str], room_id: str, channel: BridgeChannel
    ) -> None:
        """通道建好后补发暂存的 candidate；跨房间与超过 30 秒的旧候选直接丢弃。"""
        bucket = self._pending_bridge_ice.pop(key, [])
        now = asyncio.get_running_loop().time()
        for rid, candidate, ts in bucket:
            if rid != room_id or now - ts > 30.0:
                continue
            with suppress(Exception):
                await channel.ws.send(
                    json.dumps(
                        {
                            "type": "candidate",
                            "from": channel.uid,
                            "to": room_id,
                            "candidate": candidate,
                        }
                    )
                )

    async def bridge_close(self, role: str, actor_id: str, room_id: str) -> None:
        key = (role, actor_id)
        self._pending_bridge_ice.pop(key, None)
        channel = self._bridge_channels.pop(key, None)
        if channel is None:
            return
        with suppress(Exception):
            await channel.ws.send(
                json.dumps(
                    {"type": "hangup", "from": channel.uid, "to": room_id, "room_id": room_id}
                )
            )
        await self._close_bridge_channel(channel)

    async def _close_bridge_channel(self, channel: BridgeChannel) -> None:
        if channel.closed:
            return
        channel.closed = True
        if channel.reader is not None:
            channel.reader.cancel()
        with suppress(Exception):
            await channel.ws.send(
                json.dumps(
                    {
                        "type": "hangup",
                        "from": channel.uid,
                        "to": channel.room_id,
                        "room_id": channel.room_id,
                    }
                )
            )
        with suppress(Exception):
            await channel.ws.close()

    async def aclose(self) -> None:
        """幂等关闭；构造后从未建连时也必须安全返回。"""
        if self._closed:
            return
        self._closed = True
        for channel in list(self._channels.values()):
            with suppress(Exception):
                await self._close_channel(channel, "shutdown")
        for channel in list(self._bridge_channels.values()):
            await self._close_bridge_channel(channel)
        self._pending_bridge_ice.clear()
        # E13：等待撤销触发的后台重试任务收尾，避免遗留任务回调已释放的资源
        if self._close_retries:
            await asyncio.gather(*list(self._close_retries), return_exceptions=True)
