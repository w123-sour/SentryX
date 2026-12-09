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
import contextlib
import json
import logging
import ssl
from dataclasses import dataclass, field
from typing import Any

import av
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
from aiortc.sdp import candidate_from_sdp
from websockets.asyncio.client import connect as ws_connect
from websockets.asyncio.server import ServerConnection, serve
from websockets.exceptions import ConnectionClosed

LOG = logging.getLogger("voice-signaling")

CHUNK_MS = 60
SAMPLE_RATE = 16000
CHUNK_BYTES = SAMPLE_RATE * 2 * CHUNK_MS // 1000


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
                    await self.on_text("partial", content.strip())
                elif mode == "2pass-offline":
                    await self.on_text("final", content.strip())
        except (ConnectionClosed, asyncio.CancelledError):
            return
        except Exception:
            LOG.exception("FunASR 读循环异常")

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


@dataclass
class Session:
    """一个设备的 WebRTC + ASR 会话。"""

    device_code: str
    pc: RTCPeerConnection
    asr: FunAsrBridge
    tasks: set[asyncio.Task[None]] = field(default_factory=set)

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        self.tasks.clear()
        await self.asr.close()
        with contextlib.suppress(Exception):
            await self.pc.close()


def _ice_ready(pc: RTCPeerConnection) -> bool:
    return pc.iceGatheringState == "complete"


class SignalingService:
    """协议处理与 WebRTC 生命周期。"""

    def __init__(self, funasr_url: str, insecure: bool, token: str, devices: set[str]) -> None:
        self._funasr_url = funasr_url
        self._insecure = insecure
        self._token = token
        self._devices = devices

    def _authorized(self, ws: ServerConnection) -> bool:
        if not self._token:
            return True
        header = ws.request.headers.get("Authorization", "")
        return header == f"Bearer {self._token}"

    async def handle(self, ws: ServerConnection) -> None:
        if not self._authorized(ws):
            await ws.close(1008)
            return
        session: Session | None = None
        device_code = ""
        try:
            async for raw in ws:
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                kind = msg.get("type")
                if kind == "login":
                    device_code = str(msg.get("device_code") or "")
                    if self._devices and device_code not in self._devices:
                        await ws.send(json.dumps({"type": "error", "reason": "unknown_device"}))
                        await ws.close(1008)
                        return
                    await ws.send(json.dumps({"type": "login_ok"}))
                elif kind == "invite":
                    continue
                elif kind == "offer":
                    if session is not None:
                        await session.close()
                    session = await self._build_session(ws, device_code, str(msg.get("sdp") or ""))
                elif kind == "candidate":
                    if session is not None:
                        await self._add_candidate(session, msg.get("candidate"))
                elif kind == "hangup":
                    break
        except (ConnectionClosed, asyncio.CancelledError):
            pass
        except Exception:
            LOG.exception("信令会话异常")
        finally:
            if session is not None:
                await session.close()

    async def _build_session(
        self, ws: ServerConnection, device_code: str, offer_sdp: str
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

        asr.on_text = send_text
        session = Session(device_code=device_code, pc=pc, asr=asr)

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

    async def _consume_audio(self, session: Session, track: MediaStreamTrack) -> None:
        """把 Opus 解码后的音频重采样为 16k 单声道 PCM，按 60ms 送 FunASR。"""
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        buffer = bytearray()
        frames = 0
        try:
            while True:
                try:
                    frame = await asyncio.wait_for(track.recv(), timeout=3.0)
                except TimeoutError:
                    # 连续 3 秒没有新音频，视为本轮说话结束，触发 FunASR 收尾
                    if frames > 0:
                        LOG.info("音频静默 3 秒，结束本轮 ASR")
                        break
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
    parser.add_argument("--certfile", default="")
    parser.add_argument("--keyfile", default="")
    args = parser.parse_args()

    devices = {item.strip() for item in args.devices.split(",") if item.strip()}
    service = SignalingService(args.funasr_url, args.funasr_insecure, args.token, devices)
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
