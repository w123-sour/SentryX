"""Day04 播放骨架：播放回执就地消费、取消后晚到转写丢弃、未知事件透传。"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from companion.voice.runtime import DeviceChannel, SpeechConfig, SpeechRuntime

PLAYBACK_EVENT: dict[str, Any] = {
    "event_id": "evt_pb_0001",
    "event_type": "speech.playback.v1",
    "version": 1,
    "occurred_at": "2026-12-10T10:00:00+08:00",
    "trace_id": "trace_pb_0001",
    "payload": {
        "turn_id": "sess_1-1",
        "session_id": "sess_1",
        "audio_ref": "tts-local-sess_1-1",
        "started_at": "2026-12-10T09:59:59+08:00",
        "played_ms": 1200,
        "completed": True,
    },
}


class FakeClient:
    """只实现 send_text 的平板端 WebSocket。"""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send_text(self, text: str) -> None:
        self.sent.append(text)


class FakeUpstream:
    """上游语音服务的 WS；本轮测试只断言不会写入。"""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def send(self, text: str) -> None:
        self.sent.append(text)


def build_channel() -> DeviceChannel:
    return DeviceChannel(
        device_id="pad_demo_01",
        uid="pad_demo_01",
        binding_version=1,
        session_id="sess_1",
        ws=FakeUpstream(),
    )


def build_runtime(
    on_playback: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
) -> SpeechRuntime:
    return SpeechRuntime(
        SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test"),
        on_playback=on_playback,
    )


async def test_playback_event_is_consumed_and_forwarded_to_hook() -> None:
    seen: list[dict[str, Any]] = []

    async def on_playback(event: dict[str, Any]) -> None:
        seen.append(event)

    runtime = build_runtime(on_playback=on_playback)
    channel = build_channel()

    consumed = await runtime._handle_client_event(channel, json.dumps(PLAYBACK_EVENT))

    assert consumed is True
    assert len(seen) == 1
    assert seen[0]["payload"]["completed"] is True
    assert channel.ws.sent == []  # 不转发给语音上游


async def test_invalid_playback_is_dropped_without_hook() -> None:
    seen: list[dict[str, Any]] = []

    async def on_playback(event: dict[str, Any]) -> None:
        seen.append(event)

    runtime = build_runtime(on_playback=on_playback)
    channel = build_channel()
    broken = {**PLAYBACK_EVENT, "payload": {"turn_id": "sess_1-1"}}

    consumed = await runtime._handle_client_event(channel, json.dumps(broken))

    assert consumed is True
    assert seen == []


async def test_unknown_event_is_passed_upstream() -> None:
    runtime = build_runtime()
    channel = build_channel()

    consumed = await runtime._handle_client_event(
        channel, json.dumps({"type": "offer", "sdp": "v=0"})
    )

    assert consumed is False


async def test_cancelled_turn_drops_late_final_and_allows_next_turn() -> None:
    transcripts: list[dict[str, Any]] = []

    async def on_transcript(event: dict[str, Any]) -> None:
        transcripts.append(event)

    runtime = SpeechRuntime(
        SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test"),
        on_transcript=on_transcript,
    )
    channel = build_channel()
    client = FakeClient()
    channel.client = client  # type: ignore[assignment]

    await runtime._handle_client_event(
        channel,
        json.dumps(
            {
                "event_type": "speech.cancel.v1",
                "payload": {"turn_id": "sess_1-1", "reason": "interrupted"},
            }
        ),
    )
    dropped = await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_final", "text": "还没吃"}
    )
    assert dropped is True
    assert client.sent == []
    assert transcripts == []

    kept = await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_partial", "text": "我想听戏"}
    )
    assert kept is True
    assert len(transcripts) == 1
    assert transcripts[0]["payload"]["turn_id"] == "sess_1-2"


async def test_cancel_by_asr_turn_id_drops_late_final_of_that_turn() -> None:
    """U9/E23：播报 turn 与 ASR turn 不同时，按 asr_turn_id 取消同样丢弃该轮晚到 final。"""
    transcripts: list[dict[str, Any]] = []

    async def on_transcript(event: dict[str, Any]) -> None:
        transcripts.append(event)

    runtime = SpeechRuntime(
        SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test"),
        on_transcript=on_transcript,
    )
    channel = build_channel()
    channel.client = FakeClient()  # type: ignore[assignment]

    await runtime._handle_client_event(
        channel,
        json.dumps(
            {
                "event_type": "speech.cancel.v1",
                "payload": {
                    "turn_id": "playback-9",
                    "asr_turn_id": "sess_1-1",
                    "reason": "interrupted",
                },
            }
        ),
    )
    dropped = await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_final", "text": "已经吃了"}
    )
    assert dropped is True
    assert transcripts == []

    kept = await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_final", "text": "我想听戏"}
    )
    assert kept is True
    assert len(transcripts) == 1
    assert transcripts[0]["payload"]["turn_id"] == "sess_1-2"
