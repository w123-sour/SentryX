"""自建语音信令服务（Python 3.12.8）。

职责：
1. 与 companion 的 SpeechRuntime 保持课堂同形协议：login / invite / offer / candidate / hangup。
2. 用 aiortc 终结 WebRTC 音频，把 16 kHz 单声道 PCM 实时送进 FunASR 2pass。
3. 把 FunASR 的 online/offline 结果转成 call_text(asr_partial / asr_final) 回给 companion。

默认只监听本机，不依赖课堂工程；FunASR 地址通过 --funasr-url 指定。
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import ssl
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import av
import httpx
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
from aiortc.sdp import candidate_from_sdp
from websockets.asyncio.client import connect as ws_connect
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

LOG = logging.getLogger("voice-signaling")

CHUNK_MS = 60
SAMPLE_RATE = 16000
CHUNK_BYTES = SAMPLE_RATE * 2 * CHUNK_MS // 1000

# 声纹比对：只缓存最近 6 秒 PCM（实测 3 s 同人仅 0.60，6 s 注册配 3 s 查询可达 0.78）
PCM_TAIL_BYTES = SAMPLE_RATE * 2 * 6
MIN_MATCH_BYTES = SAMPLE_RATE * 2 * 3
MAX_CANDIDATES = 8

# 唤醒词：说话人无关的流式 KWS；待机音频只进这里，不进 ASR、不落盘
DEFAULT_KWS_DIR = ".cache/audio-models/kws"
DEFAULT_KWS_KEYWORDS = "scripts/fixtures/kws_keywords.txt"
# 转待机词（与 dialogue/rules.py STANDBY_KEYWORDS 同步）：静默期命中即停播报回待机。
# 短词误触发风险见 docs/development/voice-tts-bargein-flow.md §8。
STANDBY_KWS_WORDS: tuple[str, ...] = (
    "关闭",
    "退出",
    "别说话",
    "别说了",
    "休息吧",
    "回去",
    "安静点",
    "停止",
    "等一下",
    "先不说",
    "待会再说",
)
KWS_ENCODER = "encoder-epoch-12-avg-2-chunk-16-left-64.onnx"
KWS_DECODER = "decoder-epoch-12-avg-2-chunk-16-left-64.onnx"
KWS_JOINER = "joiner-epoch-12-avg-2-chunk-16-left-64.onnx"


class WakeWordEngine:
    """中文关键词检测；模型只在语音进程加载，companion 不接触。"""

    def __init__(self, model_dir: Path, keywords: Path, threshold: float) -> None:
        import importlib

        self._sherpa = importlib.import_module("sherpa_onnx")
        self._numpy = importlib.import_module("numpy")
        self._kws = self._sherpa.KeywordSpotter(
            tokens=str(model_dir / "tokens.txt"),
            encoder=str(model_dir / KWS_ENCODER),
            decoder=str(model_dir / KWS_DECODER),
            joiner=str(model_dir / KWS_JOINER),
            num_threads=1,
            keywords_file=str(keywords),
            keywords_score=1.0,
            keywords_threshold=threshold,
            provider="cpu",
        )

    @property
    def keyword(self) -> str:
        return "小伴小伴"

    def new_stream(self) -> Any:
        return self._kws.create_stream()

    def accept(self, stream: Any, chunk: bytes) -> str | None:
        """喂 60 ms 16k int16；命中返回命中词并复位该流，避免连续重复触发。"""
        samples = self._numpy.frombuffer(chunk, dtype="<i2").astype("float32") / 32768.0
        stream.accept_waveform(SAMPLE_RATE, samples)
        while self._kws.is_ready(stream):
            self._kws.decode_stream(stream)
        text = self._kws.get_result(stream)
        if not text:
            return None
        LOG.info("唤醒命中：%s", text)
        self._kws.reset_stream(stream)
        return text


def build_wake_engine(model_dir: str, keywords: str, threshold: float) -> WakeWordEngine | None:
    """模型或词表缺失时关闭语音唤醒（按键唤醒不受影响），不阻塞服务启动。"""
    if not model_dir:
        return None
    path = Path(model_dir)
    keyword_path = Path(keywords)
    if not (path / "tokens.txt").is_file() or not keyword_path.is_file():
        LOG.warning("唤醒模型或词表缺失，语音唤醒关闭：%s / %s", path, keyword_path)
        return None
    try:
        engine = WakeWordEngine(path, keyword_path.resolve(), threshold)
        LOG.info("语音唤醒已启用：%s", keyword_path.name)
        return engine
    except Exception:
        LOG.warning("唤醒模型初始化失败，语音唤醒关闭", exc_info=True)
        return None


# FunASR 2pass-offline 可能把一句话切成碎片（"还没" + "吃"）。
# 按文档 §7.2：少于 2 个字且与上一句间隔 <800ms 的离线句并入上一句。
MIN_MERGE_CHARS = 2
MERGE_WINDOW_S = 0.8

# ---------- TTS 出网脱敏：选择性 ----------
# 三层：保护 → 脱敏 → 还原
#
# 保护范围（健康数值，允许 TTS 云端拿到，长者要听清）：
#   健康指标关键词后跟的数字 → 不脱敏
# 脱敏范围（禁止出网，云端拿不到）：
#   剂量数字+单位 / 单位+数字 / 手机号 / 年份 / 中文数字+剂量单位
# 保留范围（时间、序号）：
#   不在上述两类里的数字 → 原样

_PROTECT_MARKER = "\x00PROTECT\x00"  # 占位符：不会出现在正常中文文本里

# 健康指标关键词 → 保护其后 0–4 字范围内的数字（含斜杠分隔的血压值）
_HEALTH_KEYWORDS = re.compile(r"(血压|体温|温度|血糖|心率|脉搏|血氧|胆固醇|甘油三酯|身高|体重)")

# 剂量单位（脱敏触发锚点）
_DOSE_UNITS = r"(?:mg|g|ml|mcg|μg|微克|毫克|克|毫升|粒|片|袋|勺|滴)"

# 中文数字单字（用于中文剂量匹配和身份脱敏）
_CN_DIGIT_CHARS = "零一二两三四五六七八九十百千万亿半"

# ---- 脱敏正则 ----
# 1. 数字 + 剂量单位："5mg" / "3.14g" / "10片"
_DIGIT_DOSE = re.compile(rf"\d+(?:\.\d+)?\s*{_DOSE_UNITS}")
# 2. 中文数字 + 剂量单位："两片" / "半片" / "三粒"
_CN_DOSE = re.compile(rf"[{_CN_DIGIT_CHARS}]{{1,4}}\s*{_DOSE_UNITS}")
# 3. 联系方式：11 位手机号
_PHONE = re.compile(r"\d{11}")
# 4. 年份锚定：19xx/20xx 后跟"年"（身份/病情时间锚点）
_YEAR = re.compile(r"(?:19|20)\d{2}\s*年")

# 脱敏执行顺序（先长后短，避免重叠）
_SANITIZERS = [_DIGIT_DOSE, _CN_DOSE, _PHONE, _YEAR]


def _protect_health(text: str) -> str:
    """给健康指标+数字段加保护标记。

    正则一次匹配"关键词 + 数字段"作为整体，替换成 marker 包裹的版本，
    避免数字段残留导致重复。

    例：'血压 178/105，记得按时吃药'
    → '\x00PROTECT\x00血压 178/105\x00PROTECT\x00，记得按时吃药'
    """

    def _wrap(match: re.Match) -> str:
        return f"{_PROTECT_MARKER}{match.group()}{_PROTECT_MARKER}"

    # 匹配 "健康指标关键词 + 0–10 字数字段（含空格、斜杠、温度符号）"
    kw = r"(?:血压|体温|温度|血糖|心率|脉搏|血氧|胆固醇|甘油三酯|身高|体重)"
    pattern = re.compile(kw + r"[\d./℃°c\s]{0,10}")
    return pattern.sub(_wrap, text)


def _strip_markers(text: str) -> str:
    return text.replace(_PROTECT_MARKER, "")


def _split_protected(text: str) -> list[tuple[bool, str]]:
    """按保护标记切分，返回 [(is_protected, segment), ...]。"""
    parts: list[tuple[bool, str]] = []
    current_is_protected = False
    buf: list[str] = []

    i = 0
    while i < len(text):
        if text[i:].startswith(_PROTECT_MARKER):
            # 遇到标记 → 切出前面的 segment
            if buf:
                parts.append((current_is_protected, "".join(buf)))
                buf.clear()
            i += len(_PROTECT_MARKER)
            current_is_protected = not current_is_protected
        else:
            buf.append(text[i])
            i += 1
    if buf:
        parts.append((current_is_protected, "".join(buf)))

    return parts


def sanitize_for_tts(text: str) -> tuple[str, bool]:
    """TTS 出网前选择性脱敏，返回（可播报文本, 是否发生脱敏）。

    三层逻辑：
    1. 保护——健康指标（血压/体温/血糖…）后的数字保留
    2. 脱敏——剂量数字（5mg/两片）、手机号、年份 → 替换为「若干」
    3. 保留——时间（8 点）、序号、其他普通数字原样

    例：
    '王奶奶血压 178/105，该吃 5mg 降压药啦'
    → '王奶奶血压 178/105，该吃若干降压药啦'   ← 健康数值保留，剂量脱敏
    """
    # Step 1: 标记保护段
    protected = _protect_health(text)

    # Step 2: 切分 → 只对非保护段脱敏
    parts = _split_protected(protected)
    result_parts: list[str] = []
    changed = False

    for is_protected, segment in parts:
        if is_protected:
            # 保护段：去掉标记，原样保留
            result_parts.append(_strip_markers(segment))
        else:
            # 非保护段：依次应用脱敏正则
            sanitized = segment
            for regex in _SANITIZERS:
                sanitized, count = regex.subn("若干", sanitized)
                if count > 0:
                    changed = True
            result_parts.append(sanitized)

    return "".join(result_parts), changed


def _asr_init(wav_name: str) -> dict[str, Any]:
    """FunASR 2pass 初始化帧，与 scripts/voice_l3_probe.py 完全一致。"""
    return {
        "mode": "2pass",
        "chunk_size": [5, 10, 5],
        "chunk_interval": 10,
        "encoder_chunk_look_back": 4,
        "decoder_chunk_look_back": 1,
        "audio_fs": SAMPLE_RATE,
        "wav_format": "pcm",
        "wav_name": wav_name,
        "is_speaking": True,
        "itn": True,
    }


class FunAsrBridge:
    """一条 WebRTC 会话对应一条 FunASR 2pass 连接。"""

    def __init__(self, url: str, insecure: bool, wav_name: str) -> None:
        self._url = url
        self._insecure = insecure
        self._wav_name = wav_name
        self._ws: Any = None
        self._reader: asyncio.Task[None] | None = None
        self._closed = False
        self._sent = 0
        self._seen = 0
        self.on_text: Any = None  # async (kind: str, text: str) -> None
        # 句子级状态：partial 需拼成整句草稿，final 需去重并做最小合并
        self._partial = ""
        # 上游回包没有 index 时退化为 timestamp；两者都缺则不去重
        self._last_key: Any = None
        self._pending = ""
        self._pending_at = 0.0
        # 半双工静默期：置 True 后丢弃一切 partial/final（含收尾离线尾句），
        # 保证回复播放期间的环境音不上屏、不落盘、不进后端
        self.muted = False
        self._pending_task: asyncio.Task[None] | None = None

    def _ssl(self) -> ssl.SSLContext | None:
        if self._url.startswith("ws://"):
            return None
        ctx = ssl.create_default_context()
        if self._insecure:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        return ctx

    async def open(self) -> None:
        self._ws = await ws_connect(
            self._url,
            ssl=self._ssl(),
            open_timeout=5,
            proxy=None,
        )
        await self._ws.send(json.dumps(_asr_init(self._wav_name)))
        self._reader = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        try:
            async for raw in self._ws:
                text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
                payload = json.loads(text)
                self._seen += 1
                if self._seen <= 5:
                    LOG.info("FunASR 回包 #%d：%s", self._seen, payload)
                mode = payload.get("mode")
                content = payload.get("text")
                if not isinstance(content, str) or not content.strip():
                    continue
                if mode == "2pass-online":
                    await self._handle_online(content.strip())
                elif mode == "2pass-offline":
                    await self._handle_offline(payload, content.strip())
        except (ConnectionClosed, asyncio.CancelledError):
            return
        except Exception:
            LOG.exception("FunASR 读循环异常")

    async def _emit(self, kind: str, text: str) -> None:
        if self.muted:
            return
        if self.on_text is not None and text:
            await self.on_text(kind, text)

    async def _handle_online(self, text: str) -> None:
        """在线结果是增量片段，这里拼成整句草稿再上报（契约要求 partial 是整句）。"""
        self._partial = text if text.startswith(self._partial) else self._partial + text
        await self._emit("partial", self._partial)

    async def _handle_offline(self, payload: dict[str, Any], text: str) -> None:
        """离线整段结果：按句标识去重，短碎片在 800ms 窗口内并入上一句。"""
        # 本机 FunASR 2pass 回包不带 index，用 timestamp 充当句标识
        key = payload.get("index")
        if key is None:
            key = payload.get("timestamp")
        if key is not None and key == self._last_key:
            return  # 同一句被 flush 重发，只上报一次
        if key is not None:
            self._last_key = key
        self._partial = ""
        now = time.monotonic()
        if self._pending:
            if now - self._pending_at < MERGE_WINDOW_S:
                # 上一句是短碎片且仍在窗口内：合并成一句上报
                text = self._pending + text
                self._clear_pending()
            else:
                await self._flush_pending()
        if len(text) < MIN_MERGE_CHARS:
            self._pending = text
            self._pending_at = now
            self._pending_task = asyncio.create_task(self._flush_after(MERGE_WINDOW_S))
            return
        await self._emit("final", text)

    async def _flush_after(self, delay: float) -> None:
        try:
            await asyncio.sleep(delay)
            self._pending_task = None
            await self._flush_pending()
        except asyncio.CancelledError:
            return

    async def _flush_pending(self) -> None:
        text = self._pending
        self._clear_pending()
        await self._emit("final", text)

    def _clear_pending(self) -> None:
        task = self._pending_task
        self._pending_task = None
        self._pending = ""
        # 只取消“别人”的定时器；从定时器内部调用时不能取消自己
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def send_audio(self, pcm: bytes) -> None:
        if self._closed or self._ws is None:
            return
        self._sent += 1
        if self._sent == 1:
            LOG.info("开始向 FunASR 发送音频块（%d 字节/块）", len(pcm))
        try:
            await self._ws.send(pcm)
        except ConnectionClosed:
            self._closed = True

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        # 收尾前把窗口里没等到下一句的短碎片发出去，避免吞掉半句
        with contextlib.suppress(Exception):
            await self._flush_pending()
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.send(json.dumps({"is_speaking": False, "is_end": True}))
            # 给 offline 结果留出收尾时间，再关闭连接
            if self._reader is not None:
                with contextlib.suppress(TimeoutError, asyncio.CancelledError):
                    await asyncio.wait_for(self._reader, timeout=3)
            with contextlib.suppress(Exception):
                await self._ws.close()
        if self._reader is not None and not self._reader.done():
            self._reader.cancel()

    async def restart(self, drop_pending: bool = False) -> None:
        """收尾本轮并重开连接：静默结束后会话仍能听下一轮，而不是一次性消费。

        drop_pending=True 用于静默期解除：窗口里的环境音碎片直接作废，不补发。
        """
        if drop_pending:
            self._clear_pending()
        await self.close()
        self._closed = False
        self._sent = 0
        self._seen = 0
        self._partial = ""
        self._last_key = None
        self._clear_pending()
        await self.open()


@dataclass
class Session:
    """一个设备的 WebRTC + ASR 会话。"""

    device_code: str
    pc: RTCPeerConnection
    asr: FunAsrBridge
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    # companion 会话号：speaker_match 回传时原样带回，供 companion 校验归属
    session_id: str = ""
    # companion 的设备号：login 用的是 uid，可能做过映射，这里以候选帧的 device_id 为准
    device_id: str = ""
    # 本次会话的候选：token → voiceprint_ref；只来自 companion 的 candidates 帧
    candidates: dict[str, str] = field(default_factory=dict)
    # 最近 3 秒 PCM：声纹比对的输入，只存内存、会话结束即清
    pcm_tail: bytearray = field(default_factory=bytearray)
    matched: bool = False
    # 待机唤醒：未命中唤醒词前音频只进 KWS，不进 ASR
    ws: Any = None
    awake: bool = True
    wake_stream: Any = None
    # 半双工静默期：回复播报（含等音频）期间音频只进 KWS（唤醒词+转待机词）
    reply_gated: bool = False
    # close 幂等：ICE failed 主动回收与 finally 兜底可能各调一次
    closed: bool = False

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for task in self.tasks:
            task.cancel()
        self.tasks.clear()
        self.pcm_tail.clear()
        self.wake_stream = None
        await self.asr.close()
        with contextlib.suppress(Exception):
            await self.pc.close()


@dataclass
class BridgeSession:
    """一路真人通话参与者的 WebRTC 会话：与 Session 不同，不接 FunASR、不做 ASR。

    音频桥接靠 aiortc 的轨转发：把对端 on("track") 收到的 MediaStreamTrack
    直接 addTrack 到本端 pc，aiortc 负责 Opus 编码与 20ms 推帧。
    两端都 join 后房间成立；任一方断开即整体销毁。
    """

    room_id: str
    peer_code: str  # login 用的 code：device_id 或 staff_id
    role: str  # "device" | "staff"
    pc: RTCPeerConnection
    ws: Any = None
    session_id: str = ""
    candidates: dict[str, str] = field(default_factory=dict)
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    closed: bool = False
    peer: BridgeSession | None = None  # 对端；双方 join 后互相赋值
    incoming: list[MediaStreamTrack] = field(default_factory=list)  # on("track") 收到的输入轨
    # 已把本端轨转发给哪些对端 role，防止重复 addTrack
    wired_to: set[str] = field(default_factory=set)

    async def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        for task in self.tasks:
            task.cancel()
        self.tasks.clear()
        with contextlib.suppress(Exception):
            await self.pc.close()


def _ice_ready(pc: RTCPeerConnection) -> bool:
    return pc.iceGatheringState == "complete"


@dataclass
class _Connection:
    """注册表条目：一条已完成 login 的连接；closed 在 handler 清理完成后置位。"""

    ws: Any
    closed: asyncio.Event = field(default_factory=asyncio.Event)


class SignalingService:
    """协议处理与 WebRTC 生命周期。"""

    def __init__(
        self,
        funasr_url: str,
        insecure: bool,
        token: str,
        devices: set[str],
        tts_voice: str = "zh-CN-XiaoxiaoNeural",
        tts_cache_dir: str = "deploy/tts_cache",
        tts_max_chars: int = 300,
        voiceprint_url: str = "",
        voiceprint_token: str = "",
        voiceprint_timeout_s: float = 0.6,
        wake: WakeWordEngine | None = None,
    ) -> None:
        self._funasr_url = funasr_url
        self._insecure = insecure
        self._token = token
        self._devices = devices
        self._wake = wake
        self._tts_voice = tts_voice
        self._tts_cache_dir = tts_cache_dir
        self._tts_max_chars = tts_max_chars
        self._tts_sem = asyncio.Semaphore(3)
        self._voiceprint_url = voiceprint_url
        self._voiceprint_token = voiceprint_token
        # 600 ms：与前端 final 后 700 ms 的合并窗口对齐，超时即整场通用模式
        self._voiceprint_timeout_s = voiceprint_timeout_s
        # device_code → 当前连接：同一设备重登时"新顶旧"，防止双连接并存串资源
        self._connections: dict[str, _Connection] = {}
        # 顶号串行化：两条同 code 连接同时 login 时按序顶替，避免竞态互覆盖
        self._register_lock = asyncio.Lock()
        # ICE failed 主动回收的清理任务：不能放进 session.tasks（close 会取消它们）
        self._cleanup_tasks: set[asyncio.Task[None]] = set()
        # 真人通话房间：room_id → {role: BridgeSession}。只存内存，进程重启即失效。
        self._rooms: dict[str, dict[str, BridgeSession]] = {}

    def _authorized(self, ws: ServerConnection) -> bool:
        if not self._token:
            return True
        header = ws.request.headers.get("Authorization", "")
        return header == f"Bearer {self._token}"

    async def _register(self, device_code: str, ws: ServerConnection) -> _Connection:
        """登录成功后登记连接；同 device_code 的旧连接先踢掉并等它清理完。

        全程持锁：两条同 code 连接同时 login 时按序顶替，不会出现"都去顶旧、
        后注册者覆盖先注册者"的竞态。等待有上限（3 s）：旧 handler 若卡在慢
        IO，close 已发出、读循环必然退出，超时只告警不阻塞新登录——可用性
        优先，旧 session 由 finally 兜底回收。
        """
        async with self._register_lock:
            old = self._connections.get(device_code)
            if old is not None and old.ws is ws:
                return old  # 同一条连接重复 login：幂等
            if old is not None:
                LOG.info("同一设备重登，顶掉旧连接：%s", device_code)
                await self._send(old.ws, {"type": "error", "reason": "replaced"})
                with contextlib.suppress(Exception):
                    # 4001 = 被顶替（专用码）：被顶方可据此停止自动重连，
                    # 与网络断开（1006/1011）区分，避免互顶乒乓
                    await old.ws.close(4001, "replaced")
                try:
                    await asyncio.wait_for(old.closed.wait(), timeout=3.0)
                except TimeoutError:
                    LOG.warning("旧连接清理超时（3s），继续放行新登录：%s", device_code)
            conn = _Connection(ws=ws)
            self._connections[device_code] = conn
            return conn

    def _unregister(self, device_code: str, conn: _Connection) -> None:
        """handler 收尾：只摘自己那条，不误删顶替上来的新连接。"""
        if self._connections.get(device_code) is conn:
            del self._connections[device_code]
        conn.closed.set()

    async def handle(self, ws: ServerConnection) -> None:
        if not self._authorized(ws):
            await ws.close(1008)
            return
        session: Session | None = None
        bridge: BridgeSession | None = None
        room_id = ""  # 真人通话房间；非空时 offer 走桥接而非 ASR
        device_code = ""
        device_id = ""
        conn: _Connection | None = None
        conn_code = ""
        candidates: dict[str, str] = {}
        tts_tasks: dict[str, asyncio.Task[None]] = {}
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                kind = msg.get("type")
                if kind == "login":
                    device_code = str(msg.get("device_code") or "")
                    # 真人通话的护工侧用 staff code 登录，不在设备白名单里；
                    # companion 已按 JWT 鉴权过，这里只挡设备白名单、不挡 staff。
                    login_role = str(msg.get("role") or "device")
                    if (
                        login_role == "device"
                        and self._devices
                        and device_code not in self._devices
                    ):
                        await ws.send(json.dumps({"type": "error", "reason": "unknown_device"}))
                        await ws.close(1008)
                        return
                    if device_code:
                        if conn is not None and conn_code != device_code:
                            # 同一连接换了 code 重登：先摘旧登记，避免注册表残留
                            self._unregister(conn_code, conn)
                            conn = None
                        conn = await self._register(device_code, ws)
                        conn_code = device_code
                    await ws.send(json.dumps({"type": "login_ok"}))
                elif kind == "invite":
                    continue
                elif kind == "candidates":
                    # 候选可在任意时刻到达（WS 建连即下发），重复覆盖，后到为准
                    if isinstance(msg.get("candidates"), list):
                        candidates = self._candidate_pairs(msg)
                        device_id = str(msg.get("device_id") or "") or device_id
                        if session is not None:
                            session.candidates = dict(candidates)
                            if device_id:
                                session.device_id = device_id
                            sid = str(msg.get("session_id") or "")
                            if sid:
                                session.session_id = sid
                elif kind == "offer":
                    req_room = str(msg.get("room_id") or "")
                    if req_room:
                        # 真人通话：不建 ASR 会话，走双端桥接
                        if session is not None:
                            await session.close()
                            session = None
                        room_id = req_room
                        role = str(msg.get("role") or "device")
                        if role not in ("device", "staff"):
                            await ws.send(json.dumps({"type": "error", "reason": "bad_role"}))
                            continue
                        bridge = await self._build_bridge(
                            ws,
                            device_code,
                            role,
                            room_id,
                            str(msg.get("sdp") or ""),
                            candidates=candidates,
                        )
                    else:
                        if bridge is not None:
                            await self._close_room(bridge.room_id, "replaced_by_ai")
                            bridge = None
                        if session is not None:
                            await session.close()
                        session = await self._build_session(
                            ws,
                            device_code,
                            str(msg.get("sdp") or ""),
                            candidates=candidates,
                            device_id=device_id,
                        )
                elif kind == "candidate":
                    if bridge is not None:
                        await self._add_candidate(bridge, msg.get("candidate"))
                    elif session is not None:
                        await self._add_candidate(session, msg.get("candidate"))
                elif kind == "hangup":
                    if bridge is not None:
                        await self._close_room(bridge.room_id, "hangup")
                        bridge = None
                    break
                elif kind == "tts":
                    # F4：合成进 per-turn task，接收循环不被出网合成阻塞
                    self._request_tts(ws, msg, tts_tasks)
                elif msg.get("type") == "reply_gate":
                    # 半双工静默期开关（平板发起/结束回复时发送）
                    if session is not None:
                        await self._reply_gate(
                            session, bool(msg.get("on")), bool(msg.get("resume", True))
                        )
                elif msg.get("event_type") == "speech.cancel.v1":
                    # 前端退出对话（stopVoice）发 reason=stopped：回到待机唤醒检测。
                    # interrupted 是「新回答替换旧回答」，对话仍在继续，不能重新入睡。
                    payload = msg.get("payload") or {}
                    if session is not None and payload.get("reason") == "stopped":
                        session.reply_gated = False
                        session.asr.muted = False
                        self._cancel_tts(tts_tasks)
                        self._resleep(session)
        except (ConnectionClosed, asyncio.CancelledError):
            pass
        except Exception:
            LOG.exception("信令会话异常")
        finally:
            self._cancel_tts(tts_tasks)
            if bridge is not None and not bridge.closed:
                await self._close_room(bridge.room_id, "client_disconnected")
            if session is not None:
                await session.close()
            if conn is not None:
                self._unregister(conn_code, conn)

    async def _send(self, ws: ServerConnection, payload: dict[str, Any]) -> None:
        with contextlib.suppress(ConnectionClosed):
            await ws.send(json.dumps(payload, ensure_ascii=False))

    def _request_tts(
        self,
        ws: ServerConnection,
        msg: dict[str, Any],
        tasks: dict[str, asyncio.Task[None]],
    ) -> None:
        """F4 修复：合成按 turn 起 task，接收循环继续处理控制面与后续播报。

        新请求代表平板已推进到新回复：取消未完成的旧 task（其音频平板侧
        本来就会按迟到丢弃），同时释放云端合成配额。stopped/hangup/断线
        统一走 _cancel_tts，合成不再拖住回待机与挂断。
        """
        turn_id = str(msg.get("turn_id") or "")
        if not turn_id:
            return
        self._cancel_tts(tasks)
        task = asyncio.create_task(self._synthesize_guarded(ws, msg, tasks, turn_id))
        tasks[turn_id] = task

    @staticmethod
    def _cancel_tts(tasks: dict[str, asyncio.Task[None]]) -> None:
        for task in tasks.values():
            task.cancel()
        tasks.clear()

    async def _synthesize_guarded(
        self,
        ws: ServerConnection,
        msg: dict[str, Any],
        tasks: dict[str, asyncio.Task[None]],
        turn_id: str,
    ) -> None:
        try:
            await self._synthesize(ws, msg)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOG.exception("TTS task 异常 turn=%s", turn_id)
        finally:
            current = tasks.get(turn_id)
            if current is not None and current is asyncio.current_task():
                del tasks[turn_id]

    async def _synthesize(self, ws: ServerConnection, msg: dict[str, Any]) -> None:
        """把平板发来的回复文本合成 mp3 回推；失败只回 tts_error，由前端回退本地合成。"""
        turn_id = str(msg.get("turn_id") or "")
        text = str(msg.get("text") or "").strip()
        if not turn_id or not text:
            return
        clean, masked = sanitize_for_tts(text[: self._tts_max_chars])
        try:
            audio = await self._tts_clip(clean)
        except Exception:
            LOG.warning("TTS 合成失败 turn=%s", turn_id, exc_info=True)
            await self._send(
                ws, {"type": "tts_error", "turn_id": turn_id, "reason": "TTS_UNAVAILABLE"}
            )
            return
        if masked:
            LOG.info("TTS 文本已脱敏 turn=%s", turn_id)
        await self._send(
            ws,
            {
                "type": "tts_audio",
                "turn_id": turn_id,
                "audio_ref": f"tts-{turn_id}",
                "format": "mp3",
                "audio_b64": base64.b64encode(audio).decode("ascii"),
            },
        )

    async def _tts_clip(self, text: str) -> bytes:
        """edge-tts 合成并按文本哈希缓存，避免重复出网。"""
        cache = Path(self._tts_cache_dir)
        cache.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256(f"{self._tts_voice}:{text}".encode()).hexdigest()
        clip = cache / f"{key}.mp3"
        if not clip.exists():
            # 并发上限 3：防 edge-tts 云端限流；缓存命中不占配额
            async with self._tts_sem:
                if not clip.exists():
                    await self._tts_cloud(text, clip)
        return clip.read_bytes()

    async def _tts_cloud(self, text: str, clip: Path) -> None:
        import edge_tts  # 延迟导入：未安装时只影响 TTS，不影响 ASR

        part = clip.with_suffix(".part")
        with part.open("wb") as fp:
            stream = edge_tts.Communicate(text, self._tts_voice).stream()
            async for chunk in stream:
                if chunk.get("type") == "audio":
                    fp.write(chunk["data"])
        part.replace(clip)

    @staticmethod
    def _candidate_pairs(msg: dict[str, Any]) -> dict[str, str]:
        """只接受 {token, voiceprint_ref} 形状；空列表等于清空候选。"""
        raw = msg.get("candidates")
        if not isinstance(raw, list):
            return {}
        pairs: dict[str, str] = {}
        for item in raw[:MAX_CANDIDATES]:
            if not isinstance(item, dict):
                continue
            token = str(item.get("token") or "")
            ref = str(item.get("voiceprint_ref") or "")
            if token.startswith("cnd_") and ref.startswith("vpr_"):
                pairs[token] = ref
        return pairs

    async def _build_session(
        self,
        ws: ServerConnection,
        device_code: str,
        offer_sdp: str,
        *,
        candidates: dict[str, str] | None = None,
        device_id: str = "",
    ) -> Session:
        pc = RTCPeerConnection()
        asr = FunAsrBridge(self._funasr_url, self._insecure, device_code or "device")

        async def send_text(kind: str, text: str) -> None:
            try:
                await ws.send(
                    json.dumps(
                        {"type": "call_text", "kind": f"asr_{kind}", "text": text},
                        ensure_ascii=False,
                    )
                )
                LOG.info("下发 call_text[%s]：%s", kind, text)
            except Exception:
                LOG.exception("下发 call_text 失败")
                return
            if kind == "final":
                self._maybe_match(session, ws)

        asr.on_text = send_text
        session = Session(
            device_code=device_code,
            pc=pc,
            asr=asr,
            candidates=dict(candidates or {}),
            device_id=device_id,
            ws=ws,
        )
        if self._wake is not None:
            session.wake_stream = self._wake.new_stream()
            session.awake = False

        @pc.on("track")
        def on_track(track: MediaStreamTrack) -> None:
            LOG.info("收到音频轨：%s", track.kind)
            if track.kind != "audio":
                return
            task = asyncio.create_task(self._consume_audio(session, track))
            session.tasks.add(task)
            task.add_done_callback(session.tasks.discard)

        @pc.on("connectionstatechange")
        def on_state() -> None:
            LOG.info("WebRTC 状态：%s", pc.connectionState)
            # ICE 断开/失败主动回收（ASR 桥接、音频任务、声纹缓冲），不再等 WS 断开兜底。
            # 只清 session 不动 ws：平板重开麦会在同一条 WS 上重新 offer。
            if pc.connectionState in ("failed", "closed") and not session.closed:
                task = asyncio.create_task(session.close())
                self._cleanup_tasks.add(task)
                task.add_done_callback(self._cleanup_tasks.discard)

        @pc.on("icecandidate")
        def on_candidate(candidate: Any) -> None:
            if candidate is None:
                return
            payload = {
                "type": "candidate",
                "candidate": {
                    "candidate": candidate.to_sdp(),
                    "sdpMid": candidate.sdpMid,
                    "sdpMLineIndex": candidate.sdpMLineIndex,
                },
            }
            task = asyncio.create_task(ws.send(json.dumps(payload)))
            session.tasks.add(task)
            task.add_done_callback(session.tasks.discard)

        try:
            await asr.open()
            LOG.info("FunASR 已连接：%s", self._funasr_url)
        except Exception:
            LOG.exception("FunASR 连接失败，会话仅保留信令")
        await pc.setRemoteDescription(RTCSessionDescription(sdp=offer_sdp, type="offer"))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        # 本机/内网直接等候选收齐，answer 自带 candidate，平板不必再 trickle
        for _ in range(100):
            if _ice_ready(pc):
                break
            await asyncio.sleep(0.05)
        local = pc.localDescription
        sdp = local.sdp if local is not None else ""
        await ws.send(json.dumps({"type": "answer", "sdp": sdp}))
        return session

    async def _add_candidate(self, session: Session, raw: Any) -> None:
        if not isinstance(raw, dict) or not raw.get("candidate"):
            return
        try:
            candidate = candidate_from_sdp(str(raw["candidate"]))
        except ValueError:
            return
        candidate.sdpMid = raw.get("sdpMid")
        candidate.sdpMLineIndex = raw.get("sdpMLineIndex")
        with contextlib.suppress(Exception):
            await session.pc.addIceCandidate(candidate)

    # ---------- 真人通话桥接（human_staff） ----------

    def _join_bridge(self, room: BridgeSession) -> None:
        """第二条腿到达时，把两路 PC 的音频轨交叉转发。

        关键顺序：先互相记 peer，再 addTrack(对端轨)。on("track") 回调里
        只能把轨存起来，等 setRemoteDescription 完整返回后再挂，避免新建
        transceiver 导致 answer 多出 m-line（讲义里的坑 1/坑 2）。
        """
        members = self._rooms.setdefault(room.room_id, {})
        peer = next((m for role, m in members.items() if role != room.role), None)
        members[room.role] = room
        if peer is None:
            LOG.info("桥接房间等待对端 room=%s role=%s", room.room_id, room.role)
            return
        room.peer = peer
        peer.peer = room

        # setRemoteDescription 已完整返回，transceiver 建好，此时 addTrack 会复用
        # 而不是新建 m-line（讲义坑 1/坑 2）。两路都收集到轨后才交叉挂接。
        def wire_once(src: BridgeSession, dst: BridgeSession) -> None:
            if dst.role in src.wired_to or not src.incoming or dst.closed:
                return
            src.wired_to.add(dst.role)
            for track in src.incoming:
                if track.kind == "audio":
                    LOG.info("桥接转发音轨 room=%s %s → %s", src.room_id, src.role, dst.role)
                    dst.pc.addTrack(track)

        wire_once(room, peer)
        wire_once(peer, room)
        LOG.info("桥接房间已连通 room=%s roles=%s", room.room_id, list(members))

    async def _close_room(self, room_id: str, reason: str = "hangup") -> None:
        members = self._rooms.pop(room_id, {})
        if not members:
            return
        LOG.info("桥接房间销毁 room=%s reason=%s members=%d", room_id, reason, len(members))
        for member in members.values():
            member.peer = None
            await member.close()

    async def _build_bridge(
        self,
        ws: ServerConnection,
        peer_code: str,
        role: str,
        room_id: str,
        offer_sdp: str,
        candidates: dict[str, str] | None = None,
    ) -> BridgeSession:
        """为真人通话建一路 PC：不接 FunASR、不跑 KWS、不落 PCM。"""
        # aiortc 默认配置带公网 STUN，局域网环境连不上会白等 5 秒，
        # 两路真人通话串行就变 10 秒，直接把 companion 的 8 秒超时顶穿。
        # 局域网 host candidate 足够，显式清空 iceServers 后 ICE 收集从 ~5s 降到 ~16ms。
        pc = RTCPeerConnection(configuration=RTCConfiguration(iceServers=[]))
        room = BridgeSession(
            room_id=room_id,
            peer_code=peer_code,
            role=role,
            pc=pc,
            ws=ws,
            candidates=dict(candidates or {}),
        )

        @pc.on("track")
        def on_bridge_track(track: MediaStreamTrack) -> None:
            # 只收集，不在这里 addTrack：此刻 transceiver 还没建好，
            # 贸然 addTrack 会新建 m-line 导致 answer 被浏览器拒绝。
            if track.kind == "audio":
                room.incoming.append(track)

        @pc.on("connectionstatechange")
        def on_bridge_state() -> None:
            if pc.connectionState in ("failed", "closed") and not room.closed:
                task = asyncio.create_task(self._close_room(room_id, "transport_error"))
                self._cleanup_tasks.add(task)
                task.add_done_callback(self._cleanup_tasks.discard)

        @pc.on("icecandidate")
        def on_bridge_candidate(candidate: Any) -> None:
            if candidate is None:
                return
            payload = {
                "type": "candidate",
                "candidate": {
                    "candidate": candidate.to_sdp(),
                    "sdpMid": candidate.sdpMid,
                    "sdpMLineIndex": candidate.sdpMLineIndex,
                },
            }
            task = asyncio.create_task(ws.send(json.dumps(payload)))
            room.tasks.add(task)
            task.add_done_callback(room.tasks.discard)

        await pc.setRemoteDescription(RTCSessionDescription(sdp=offer_sdp, type="offer"))
        # 真人通话必须双向：setRemoteDescription 后 audio transceiver 默认 recvonly，
        # createAnswer 会产出 a=recvonly，浏览器端不会激活 receiver；后面 _join_bridge
        # 交叉 addTrack 也不会触发浏览器 ontrack（没有重协商）。显式设为 sendrecv，
        # 让 answer 声明双向，浏览器才会建 receiver 并收到对端音轨。
        for transceiver in pc.getTransceivers():
            if transceiver.kind == "audio":
                transceiver.direction = "sendrecv"
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        for _ in range(100):
            if _ice_ready(pc):
                break
            await asyncio.sleep(0.05)
        local = pc.localDescription
        await ws.send(json.dumps({"type": "answer", "sdp": local.sdp if local else ""}))
        self._join_bridge(room)
        return room

    def _maybe_match(self, session: Session, ws: ServerConnection) -> None:
        """首个 final 后只比对一次；单人间候选 ≤1 或未配置声纹服务时直接跳过。"""
        if session.matched or len(session.candidates) <= 1:
            return
        if not self._voiceprint_url or not self._voiceprint_token:
            return
        if len(session.pcm_tail) < MIN_MATCH_BYTES:
            return
        session.matched = True
        task = asyncio.create_task(self._match_speaker(session, ws))
        session.tasks.add(task)
        task.add_done_callback(session.tasks.discard)

    async def _match_speaker(self, session: Session, ws: ServerConnection) -> None:
        """异步比对，600 ms 预算；失败/超时本会话保持通用模式，不重试、不阻塞 ASR。"""
        pcm = bytes(session.pcm_tail[-PCM_TAIL_BYTES:])
        payload = {
            "pcm_b64": base64.b64encode(pcm).decode("ascii"),
            "candidates": [
                {"token": token, "voiceprint_ref": ref} for token, ref in session.candidates.items()
            ],
        }
        try:
            async with httpx.AsyncClient(timeout=self._voiceprint_timeout_s) as client:
                response = await client.post(
                    f"{self._voiceprint_url.rstrip('/')}/internal/speaker/match",
                    json=payload,
                    headers={"Authorization": f"Bearer {self._voiceprint_token}"},
                )
        except Exception:
            LOG.warning("声纹比对失败，本会话保持通用模式", exc_info=True)
            return
        if response.status_code != 200:
            LOG.warning("声纹比对返回 %d，本会话保持通用模式", response.status_code)
            return
        try:
            result = response.json()
        except ValueError:
            return
        if not isinstance(result, dict) or not result.get("candidate_token"):
            return
        await self._send(
            ws,
            {
                "type": "speaker_match",
                "device_id": session.device_id,
                "session_id": session.session_id,
                "candidate_token": str(result.get("candidate_token")),
                "similarity": float(result.get("similarity") or 0.0),
                "model_version": str(result.get("model_version") or "unknown"),
            },
        )

    def _resleep(self, session: Session) -> None:
        """一轮对话结束（前端退出对话）：回到待机，音频重新只进唤醒检测。"""
        if not session.awake:
            return
        session.awake = False
        if self._wake is not None:
            session.wake_stream = self._wake.new_stream()
        LOG.info("设备回到待机唤醒检测：%s", session.device_code)

    async def _reply_gate(self, session: Session, on: bool, resume: bool) -> None:
        """半双工静默期：回复期间音频只进 KWS（唤醒词/转待机词），不进 ASR、不做声纹、不落盘。

        on=True：闸住 ASR 输出（muted）并切到 KWS 流；
        on=False：解除闸门；resume=True 恢复普通收音，False 回待机唤醒检测。
        解除时重开 ASR 并丢弃静默期缓冲，避免环境音尾巴漏进下一轮。
        """
        if on:
            session.reply_gated = True
            session.awake = False
            session.asr.muted = True
            if self._wake is not None:
                session.wake_stream = self._wake.new_stream()
            LOG.info("回复静默期开启：%s", session.device_code)
            return
        was_gated = session.reply_gated
        session.reply_gated = False
        if resume:
            session.awake = True
        else:
            session.awake = False
            if self._wake is not None:
                session.wake_stream = self._wake.new_stream()
        if was_gated:
            # muted 保持到重开完成：收尾离线尾句一并丢弃
            with contextlib.suppress(Exception):
                await session.asr.restart(drop_pending=True)
        session.asr.muted = False
        LOG.info("回复静默期解除（resume=%s）：%s", resume, session.device_code)

    async def _gate_wake(self, session: Session, chunk: bytes) -> bool:
        """待机/静默期音频只进 KWS：未命中返回 False，不进 ASR、不做声纹、不落盘。"""
        if session.awake or self._wake is None or session.wake_stream is None:
            return True
        keyword = self._wake.accept(session.wake_stream, chunk)
        if not keyword:
            return False
        if not isinstance(keyword, str):  # 旧测试桩返回 bool：退化为默认唤醒词
            keyword = self._wake.keyword
        if keyword in STANDBY_KWS_WORDS:
            if not session.reply_gated:
                return False  # 待机期说待机词：保持待机，不唤醒
            # 静默期听到转待机词：停播报回待机（平板侧 stopVoice 会再发 stopped 确认）
            session.reply_gated = False
            with contextlib.suppress(Exception):
                await session.asr.restart(drop_pending=True)
            session.asr.muted = False
            session.awake = False
            session.wake_stream = self._wake.new_stream()
            await self._send(
                session.ws,
                {
                    "type": "wake",
                    "device_id": session.device_id,
                    "keyword": keyword,
                    "standby": True,
                },
            )
            LOG.info("静默期转待机词命中：%s（%s）", keyword, session.device_code)
            return False
        was_gated = session.reply_gated
        session.reply_gated = False
        session.awake = True
        if was_gated:
            with contextlib.suppress(Exception):
                await session.asr.restart(drop_pending=True)
        session.asr.muted = False
        # 唤醒词本身那一块不进 ASR，避免「小伴小伴」被当成用户发言
        await self._send(
            session.ws,
            {
                "type": "wake",
                "device_id": session.device_id,
                "keyword": keyword,
            },
        )
        LOG.info("设备已唤醒：%s", session.device_code)
        return False

    @staticmethod
    def _remember_pcm(session: Session, chunk: bytes) -> None:
        """保留最近 6 秒 PCM 作为声纹输入；只存内存，会话结束即清。"""
        session.pcm_tail.extend(chunk)
        overflow = len(session.pcm_tail) - PCM_TAIL_BYTES
        if overflow > 0:
            del session.pcm_tail[:overflow]

    async def _consume_audio(self, session: Session, track: MediaStreamTrack) -> None:
        """把 Opus 解码后的音频重采样为 16k 单声道 PCM，按 60ms 送 FunASR。

        常驻循环：静默 3 秒只收尾本轮 ASR 并重开等下一轮，不退出任务——
        否则会话第一轮后就「失聪」，唤醒词再也听不到（只能唤醒一次的根因）。
        """
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        buffer = bytearray()
        frames = 0
        try:
            while True:
                try:
                    frame = await asyncio.wait_for(track.recv(), timeout=3.0)
                except TimeoutError:
                    # 连续 3 秒没有新音频：收尾本轮 ASR；待机阶段没送过音频则不必重开
                    if frames > 0 and session.awake:
                        LOG.info("音频静默 3 秒，收尾本轮 ASR 并重开等下一轮")
                        frames = 0
                        buffer.clear()
                        with contextlib.suppress(Exception):
                            await session.asr.restart()
                    continue
                if frames == 0:
                    LOG.info("收到首帧音频：%s Hz %s", frame.sample_rate, frame.layout.name)
                frames += 1
                outs = resampler.resample(frame)
                if frames <= 3:
                    LOG.info(
                        "重采样：输入 %d 样本，输出 %d 帧，字节 %s",
                        frame.samples,
                        len(outs),
                        [len(bytes(item.planes[0])) for item in outs],
                    )
                for out in outs:
                    buffer.extend(bytes(out.planes[0]))
                    while len(buffer) >= CHUNK_BYTES:
                        chunk = bytes(buffer[:CHUNK_BYTES])
                        del buffer[:CHUNK_BYTES]
                        if not await self._gate_wake(session, chunk):
                            continue
                        self._remember_pcm(session, chunk)
                        await session.asr.send_audio(chunk)
        except (MediaStreamError, asyncio.CancelledError):
            return
        except Exception:
            LOG.exception("音频消费异常")
        finally:
            await session.asr.close()


def _ssl_context(certfile: str, keyfile: str) -> ssl.SSLContext | None:
    if not certfile or not keyfile:
        return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile, keyfile)
    return ctx


async def main() -> None:
    parser = argparse.ArgumentParser(description="自建语音信令服务（3.12.8）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--funasr-url", default="wss://127.0.0.1:10096")
    parser.add_argument("--funasr-insecure", action="store_true", default=True)
    parser.add_argument(
        "--token", default="", help="为空则不校验 Bearer；建议与 SPEECH_INTERNAL_TOKEN 一致"
    )
    parser.add_argument("--devices", default="", help="允许的 device_code，逗号分隔；空=不限制")
    parser.add_argument("--tts-voice", default="zh-CN-XiaoxiaoNeural", help="edge-tts 音色")
    parser.add_argument("--tts-cache-dir", default="deploy/tts_cache", help="合成结果缓存目录")
    parser.add_argument("--tts-max-chars", type=int, default=300, help="单次播报最大字符数")
    parser.add_argument(
        "--voiceprint-url", default=os.getenv("VOICEPRINT_BASE_URL", ""), help="8766 声纹服务地址"
    )
    parser.add_argument(
        "--voiceprint-token",
        default=os.getenv("VOICEPRINT_INTERNAL_TOKEN", ""),
        help="8766 内部令牌；与 SPEECH_INTERNAL_TOKEN 相互独立",
    )
    parser.add_argument(
        "--voiceprint-timeout", type=float, default=0.6, help="声纹比对超时（秒），超时即通用模式"
    )
    parser.add_argument(
        "--wake-model-dir",
        default=DEFAULT_KWS_DIR,
        help="KWS 模型目录；不存在则关闭语音唤醒",
    )
    parser.add_argument(
        "--wake-keywords", default=DEFAULT_KWS_KEYWORDS, help="唤醒词表（拼音 token + @中文）"
    )
    parser.add_argument("--wake-threshold", type=float, default=0.25, help="唤醒阈值，越低越灵敏")
    parser.add_argument("--no-wake", action="store_true", help="关闭语音唤醒，只保留按键唤醒")
    parser.add_argument("--certfile", default="")
    parser.add_argument("--keyfile", default="")
    args = parser.parse_args()

    devices = {item.strip() for item in args.devices.split(",") if item.strip()}
    service = SignalingService(
        args.funasr_url,
        args.funasr_insecure,
        args.token,
        devices,
        tts_voice=args.tts_voice,
        tts_cache_dir=args.tts_cache_dir,
        tts_max_chars=args.tts_max_chars,
        voiceprint_url=args.voiceprint_url,
        voiceprint_token=args.voiceprint_token,
        voiceprint_timeout_s=args.voiceprint_timeout,
        wake=None
        if args.no_wake
        else build_wake_engine(args.wake_model_dir, args.wake_keywords, args.wake_threshold),
    )
    async with serve(
        service.handle,
        args.host,
        args.port,
        ssl=_ssl_context(args.certfile, args.keyfile),
    ):
        LOG.info("语音信令服务已启动：%s:%d → %s", args.host, args.port, args.funasr_url)
        await asyncio.Future()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
