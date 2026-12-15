"""E10-D 冻结回归：turn_id 语义（成员3 裁决 2026-12-15，成员4 冻结）。

冻结口径见 docs/development/voice-turn-id-frozen.md：
服务端签发、partial 开句/final 复用并闭句、取消即弃且不复用、
会话级前缀、契约 Id 正则、信封形状不变。改这些语义=改契约，
需成员1＋care＋语音三方签认。
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from companion.voice.runtime import DeviceChannel, SpeechConfig, SpeechRuntime

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _channel(session_id: str) -> DeviceChannel:
    channel = DeviceChannel(
        device_id="pad_01",
        uid="pad_01",
        binding_version=1,
        session_id=session_id,
        ws=object(),
    )
    channel.trace_id = "trace_frozen"
    return channel


def _runtime(events: list[dict[str, Any]]) -> SpeechRuntime:
    async def collect(event: dict[str, Any]) -> None:
        events.append(event)

    return SpeechRuntime(
        SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test"),
        on_transcript=collect,
    )


@pytest.mark.asyncio
async def test_turn_id_matches_contract_pattern_and_session_prefix() -> None:
    events: list[dict[str, Any]] = []
    runtime = _runtime(events)
    channel = _channel("sess_frozen_a")
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_partial", "text": "胸口疼"}
    )
    turn_id = events[0]["payload"]["turn_id"]
    assert ID_RE.fullmatch(turn_id), "turn_id 必须满足契约 Id 正则"
    assert turn_id.startswith("sess_frozen_a-"), "会话级前缀：重连=新会话=新标识"
    await runtime.aclose()


@pytest.mark.asyncio
async def test_final_only_stream_opens_and_closes_turns() -> None:
    """无 partial 直达 final 也签发标识；闭句后下一句自增，不复用。"""
    events: list[dict[str, Any]] = []
    runtime = _runtime(events)
    channel = _channel("sess_f")
    for text in ("快来帮我。", "我胸口疼。"):
        await runtime._emit_transcript(
            channel, {"type": "call_text", "kind": "asr_final", "text": text}
        )
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_partial", "text": "第三句"}
    )
    assert [e["payload"]["turn_id"] for e in events] == [
        "sess_f-1",
        "sess_f-2",
        "sess_f-3",
    ]
    await runtime.aclose()


@pytest.mark.asyncio
async def test_cancelled_turn_dropped_and_never_reemitted() -> None:
    """取消登记后晚到 final 丢弃（不写库入口）；后续新句用新标识。"""
    events: list[dict[str, Any]] = []
    runtime = _runtime(events)
    channel = _channel("sess_c")
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_partial", "text": "帮我"}
    )
    cancelled = events[-1]["payload"]["turn_id"]
    await runtime._handle_client_event(
        channel,
        json.dumps(
            {
                "event_type": "speech.cancel.v1",
                "payload": {"turn_id": cancelled, "reason": "interrupted"},
            }
        ),
    )
    dropped = await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_final", "text": "帮我帮我"}
    )
    assert dropped is True
    assert len(events) == 1, "被取消 turn 的晚到 final 不得进入消费方"
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_partial", "text": "新的一句"}
    )
    assert events[-1]["payload"]["turn_id"] != cancelled
    assert events[-1]["payload"]["turn_id"] == "sess_c-2"
    await runtime.aclose()


@pytest.mark.asyncio
async def test_transcript_envelope_shape_frozen() -> None:
    events: list[dict[str, Any]] = []
    runtime = _runtime(events)
    channel = _channel("sess_e")
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_partial", "text": "你好"}
    )
    event = events[0]
    assert event["event_type"] == "speech.transcript.v1"
    assert event["version"] == 1
    assert set(event["payload"]) == {"turn_id", "kind", "text", "confidence"}
    assert event["payload"]["kind"] == "partial"
    assert event["trace_id"] == "trace_frozen"
    assert event["event_id"] and event["occurred_at"]
    await runtime.aclose()


@pytest.mark.asyncio
async def test_new_session_same_text_gets_new_id() -> None:
    """重连后复述=新事件：同文本不同会话不得共用标识（去重粒度=一次报告）。"""
    events: list[dict[str, Any]] = []
    runtime = _runtime(events)
    for session in ("sess_r1", "sess_r2"):
        channel = _channel(session)
        await runtime._emit_transcript(
            channel, {"type": "call_text", "kind": "asr_final", "text": "我胸口疼"}
        )
    first, second = (e["payload"]["turn_id"] for e in events)
    assert first != second
    assert first.startswith("sess_r1-") and second.startswith("sess_r2-")
    await runtime.aclose()
