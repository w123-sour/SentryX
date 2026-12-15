"""E10-D 来源核验登记簿回归（成员3 裁决规格：六要素＋重试窗口）。

语音侧只记 device/session/turn 状态，不持 elder_id；消费方写闸参考
TurnVerification.writable。伪造/跨设备/跨会话/未定稿/已取消/超窗一律不可写。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from companion.voice.runtime import DeviceChannel, SpeechConfig, SpeechRuntime
from companion.voice.turns import TurnRegistry


def _clock_box() -> tuple[list[float], Callable[[], float]]:
    box = [0.0]

    def clock() -> float:
        return box[0]

    return box, clock


def test_open_finalize_and_six_element_verify() -> None:
    _box, clock = _clock_box()
    registry = TurnRegistry(clock=clock)
    registry.open("pad_01", "sess_a", "sess_a-1")
    before = registry.verify("pad_01", "sess_a-1", "sess_a")
    assert before.known and before.device_match and before.session_match
    assert not before.finalized and not before.cancelled and before.within_window
    assert not before.writable, "未定稿不得触发个人写入"
    registry.finalize("pad_01", "sess_a", "sess_a-1")
    after = registry.verify("pad_01", "sess_a-1", "sess_a")
    assert after.finalized and after.writable
    wrong_session = registry.verify("pad_01", "sess_a-1", "sess_b")
    assert wrong_session.known and not wrong_session.session_match
    assert not wrong_session.writable


def test_unknown_and_cross_device_are_not_writable() -> None:
    _box, clock = _clock_box()
    registry = TurnRegistry(clock=clock)
    registry.open("pad_01", "sess_a", "sess_a-1")
    registry.finalize("pad_01", "sess_a", "sess_a-1")
    assert not registry.verify("pad_02", "sess_a-1").writable, "跨设备不得关联"
    assert not registry.verify("pad_01", "sess_a-99").known, "伪造 turn 核验为未知"


def test_cancel_tombstone_blocks_late_finalize() -> None:
    _box, clock = _clock_box()
    registry = TurnRegistry(clock=clock)
    registry.cancel("pad_01", "sess_a", "sess_a-1")  # 取消先于 partial 到达
    registry.open("pad_01", "sess_a", "sess_a-1")
    registry.finalize("pad_01", "sess_a", "sess_a-1")
    result = registry.verify("pad_01", "sess_a-1")
    assert result.cancelled and not result.writable


def test_retry_window_then_expiry_degrades_to_unknown() -> None:
    box, clock = _clock_box()
    registry = TurnRegistry(window_s=600.0, clock=clock)
    registry.open("pad_01", "sess_a", "sess_a-1")
    registry.finalize("pad_01", "sess_a", "sess_a-1")
    box[0] = 599.0
    assert registry.verify("pad_01", "sess_a-1").writable, "窗口内重试可核验"
    box[0] = 601.0
    expired = registry.verify("pad_01", "sess_a-1")
    assert not expired.within_window and not expired.writable
    assert not registry.verify("pad_01", "sess_a-1").known, "过期清理后按未知降级"


def _channel(session_id: str) -> DeviceChannel:
    channel = DeviceChannel(
        device_id="pad_01",
        uid="pad_01",
        binding_version=1,
        session_id=session_id,
        ws=object(),
    )
    channel.trace_id = "trace_registry"
    return channel


def _runtime(events: list[dict[str, Any]]) -> SpeechRuntime:
    async def collect(event: dict[str, Any]) -> None:
        events.append(event)

    return SpeechRuntime(
        SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test"),
        on_transcript=collect,
    )


@pytest.mark.asyncio
async def test_runtime_registers_issued_and_finalized_turns() -> None:
    events: list[dict[str, Any]] = []
    runtime = _runtime(events)
    channel = _channel("sess_r")
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_partial", "text": "快来帮我"}
    )
    turn_id = events[-1]["payload"]["turn_id"]
    assert not runtime.verify_turn("pad_01", turn_id).writable
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_final", "text": "快来帮我，我胸口疼"}
    )
    assert runtime.verify_turn("pad_01", turn_id, "sess_r").writable
    assert not runtime.verify_turn("pad_01", turn_id, "sess_other").session_match
    await runtime.aclose()


@pytest.mark.asyncio
async def test_runtime_cancel_marks_registry_and_drops_late_final() -> None:
    events: list[dict[str, Any]] = []
    runtime = _runtime(events)
    channel = _channel("sess_c")
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_partial", "text": "帮我"}
    )
    turn_id = events[-1]["payload"]["turn_id"]
    await runtime._handle_client_event(
        channel,
        json.dumps(
            {
                "event_type": "speech.cancel.v1",
                "payload": {"turn_id": turn_id, "reason": "interrupted"},
            }
        ),
    )
    result = runtime.verify_turn("pad_01", turn_id)
    assert result.cancelled and not result.writable
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_final", "text": "帮我帮我"}
    )
    assert len(events) == 1, "被取消 turn 的晚到 final 不得进入消费方"
    await runtime.aclose()


@pytest.mark.asyncio
async def test_runtime_turn_verifier_exposes_registry_readonly() -> None:
    events: list[dict[str, Any]] = []
    runtime = _runtime(events)
    channel = _channel("sess_v")
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_final", "text": "我胸口疼"}
    )
    turn_id = events[-1]["payload"]["turn_id"]
    assert runtime.turn_verifier.verify("pad_01", turn_id).writable
    await runtime.aclose()
