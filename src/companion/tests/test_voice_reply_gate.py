"""半双工静默期服务端回归（2026-12-15）：回复期间音频只进 KWS，不进 ASR/不落盘。

覆盖：闸门开关、静默期唤醒词/转待机词命中、待机期待机词不唤醒、
解除闸门丢弃环境音缓冲（restart drop_pending）、muted 抑制转写上报。
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "voice_signaling_service.py"


def _load_signaling() -> ModuleType:
    existing = sys.modules.get("voice_signaling_service")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("voice_signaling_service", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["voice_signaling_service"] = module
    spec.loader.exec_module(module)
    return module


class _Ws:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


class _FakeAsr:
    def __init__(self) -> None:
        self.muted = False
        self.audio: list[bytes] = []
        self.restarts: list[bool] = []

    async def send_audio(self, chunk: bytes) -> None:
        self.audio.append(chunk)

    async def restart(self, drop_pending: bool = False) -> None:
        self.restarts.append(drop_pending)

    async def close(self) -> None:
        return None


class _FakeWake:
    def __init__(self, hits: list[str | None]) -> None:
        self._hits = list(hits)

    keyword = "小伴小伴"

    def new_stream(self) -> object:
        return object()

    def accept(self, stream: object, chunk: bytes) -> str | None:
        return self._hits.pop(0) if self._hits else None


def _service(wake: Any) -> Any:
    module = _load_signaling()
    return module.SignalingService("ws://127.0.0.1:10096", True, "t", set(), wake=wake)


def _session(module: ModuleType, asr: Any, ws: _Ws, **kw: Any) -> Any:
    return module.Session(
        device_code="pad_01", pc=object(), asr=asr, device_id="pad_01", ws=ws, **kw
    )


async def test_gate_on_blocks_asr_and_mutes_transcripts() -> None:
    module = _load_signaling()
    asr = _FakeAsr()
    service = _service(_FakeWake([None]))
    session = _session(module, asr, _Ws(), awake=True, wake_stream=object())

    await service._reply_gate(session, True, True)

    assert session.reply_gated is True
    assert session.awake is False
    assert asr.muted is True
    # 静默期音频只进 KWS：未命中不放行进 ASR
    assert await service._gate_wake(session, b"\x00\x00") is False
    assert asr.audio == []


async def test_gate_wake_hit_resumes_and_drops_buffer() -> None:
    module = _load_signaling()
    asr = _FakeAsr()
    ws = _Ws()
    service = _service(_FakeWake(["小伴小伴"]))
    session = _session(module, asr, ws, awake=True, wake_stream=object())
    await service._reply_gate(session, True, True)

    assert await service._gate_wake(session, b"\x00\x00") is False

    assert session.awake is True
    assert session.reply_gated is False
    assert asr.muted is False
    assert asr.restarts == [True]  # 环境音缓冲丢弃
    assert ws.sent == [{"type": "wake", "device_id": "pad_01", "keyword": "小伴小伴"}]


async def test_gate_standby_hit_returns_to_standby() -> None:
    module = _load_signaling()
    asr = _FakeAsr()
    ws = _Ws()
    service = _service(_FakeWake(["关闭"]))
    session = _session(module, asr, ws, awake=True, wake_stream=object())
    await service._reply_gate(session, True, True)

    assert await service._gate_wake(session, b"\x00\x00") is False

    assert session.awake is False
    assert session.reply_gated is False
    assert asr.restarts == [True]
    assert ws.sent == [{"type": "wake", "device_id": "pad_01", "keyword": "关闭", "standby": True}]


async def test_idle_standby_word_does_not_wake() -> None:
    module = _load_signaling()
    asr = _FakeAsr()
    ws = _Ws()
    service = _service(_FakeWake(["退出"]))
    session = _session(module, asr, ws, awake=False, wake_stream=object())

    assert await service._gate_wake(session, b"\x00\x00") is False

    assert session.awake is False
    assert ws.sent == []


async def test_gate_off_resume_controls_listening() -> None:
    module = _load_signaling()
    asr = _FakeAsr()
    service = _service(_FakeWake([]))
    session = _session(module, asr, _Ws(), awake=True, wake_stream=object())
    await service._reply_gate(session, True, True)

    await service._reply_gate(session, False, True)
    assert session.awake is True
    assert asr.muted is False
    assert asr.restarts == [True]

    await service._reply_gate(session, True, True)
    await service._reply_gate(session, False, False)
    assert session.awake is False
    assert session.reply_gated is False


async def test_muted_bridge_suppresses_emit() -> None:
    module = _load_signaling()
    bridge = module.FunAsrBridge("ws://127.0.0.1:10096", True, "t")
    seen: list[tuple[str, str]] = []

    async def on_text(kind: str, text: str) -> None:
        seen.append((kind, text))

    bridge.on_text = on_text
    bridge.muted = True
    await bridge._emit("final", "环境音")
    assert seen == []
    bridge.muted = False
    await bridge._emit("final", "正常话")
    assert seen == [("final", "正常话")]
