"""唤醒词门控：待机音频只进 KWS，命中才放行进 ASR。"""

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


class _Asr:
    """最小 ASR 桩：静默期解除会写 muted / 调 restart。"""

    muted = False

    async def restart(self, drop_pending: bool = False) -> None:
        return None

    async def close(self) -> None:
        return None


class _FakeWake:
    """按预设序列返回命中结果，模拟 KWS。"""

    keyword = "小伴小伴"

    def __init__(self, hits: list[bool]) -> None:
        self._hits = list(hits)

    def new_stream(self) -> object:
        return object()

    def accept(self, stream: object, chunk: bytes) -> bool:
        return self._hits.pop(0) if self._hits else False


def _service(wake: Any) -> Any:
    module = _load_signaling()
    return module.SignalingService("ws://127.0.0.1:10096", True, "t", set(), wake=wake)


async def test_gate_keeps_audio_out_of_asr_until_hit() -> None:
    module = _load_signaling()
    service = _service(_FakeWake([False, True, False]))
    ws = _Ws()
    session = module.Session(
        device_code="pad_01",
        pc=object(),
        asr=_Asr(),
        device_id="pad_01",
        ws=ws,
        wake_stream=object(),
        awake=False,
    )

    assert await service._gate_wake(session, b"\x00\x00") is False
    assert session.awake is False
    assert ws.sent == []

    # 命中那一块被丢弃，避免「小伴小伴」被当成用户发言
    assert await service._gate_wake(session, b"\x00\x00") is False
    assert session.awake is True
    assert ws.sent == [{"type": "wake", "device_id": "pad_01", "keyword": "小伴小伴"}]

    assert await service._gate_wake(session, b"\x00\x00") is True


async def test_gate_passthrough_when_wake_disabled() -> None:
    module = _load_signaling()
    service = _service(None)
    session = module.Session(device_code="pad_01", pc=object(), asr=object())

    assert await service._gate_wake(session, b"\x00\x00") is True


def test_build_engine_disabled_without_model() -> None:
    module = _load_signaling()

    assert module.build_wake_engine("", "kws.txt", 0.25) is None
    assert module.build_wake_engine("missing-dir", "missing.txt", 0.25) is None


async def test_resleep_returns_to_standby_and_rebuilds_wake_stream() -> None:
    """F1 回归：stopped 回睡后 awake=False、wake_stream 重建，音频重新只进 KWS。"""
    module = _load_signaling()
    service = _service(_FakeWake([False, True]))
    ws = _Ws()
    old_stream = object()
    session = module.Session(
        device_code="pad_01",
        pc=object(),
        asr=_Asr(),
        device_id="pad_01",
        ws=ws,
        wake_stream=old_stream,
        awake=True,
    )

    service._resleep(session)

    assert session.awake is False
    assert session.wake_stream is not old_stream
    # 回睡后未命中音频不得进 ASR；命中才放行（与待机首轮同语义）
    assert await service._gate_wake(session, b"\x00\x00") is False
    assert session.awake is False
    assert await service._gate_wake(session, b"\x00\x00") is False
    assert session.awake is True


async def test_resleep_idempotent_when_already_asleep() -> None:
    """重复 stopped 安全：已待机时不重建 wake_stream、不抛异常。"""
    module = _load_signaling()
    service = _service(_FakeWake([]))
    stream = object()
    session = module.Session(
        device_code="pad_01",
        pc=object(),
        asr=_Asr(),
        device_id="pad_01",
        ws=_Ws(),
        wake_stream=stream,
        awake=False,
    )

    service._resleep(session)

    assert session.awake is False
    assert session.wake_stream is stream
