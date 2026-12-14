"""F1 回归（Day09）：stopped 取消就地消费后透传上游一次，interrupted 不透传。

代理路径下 8765 的回睡分支只认 speech.cancel(reason=stopped)；
此前 companion 就地消费不透传，导致首次唤醒后代机门常开（环境音进 ASR）。
本文件锁定透传语义：stopped 透传恰好一次、interrupted/播放回执不透传、
上游发送失败不炸平板会话、重复 stopped 逐次透传（8765 侧幂等）。
"""

from __future__ import annotations

import json
from typing import Any

from companion.voice.runtime import DeviceChannel, SpeechConfig, SpeechRuntime


class FakeUpstream:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[str] = []
        self._fail = fail

    async def send(self, text: str) -> None:
        if self._fail:
            raise ConnectionError("upstream closed")
        self.sent.append(text)


def build_channel(fail: bool = False) -> DeviceChannel:
    return DeviceChannel(
        device_id="pad_demo_01",
        uid="pad_demo_01",
        binding_version=1,
        session_id="sess_1",
        ws=FakeUpstream(fail=fail),
    )


def build_runtime() -> SpeechRuntime:
    return SpeechRuntime(SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test"))


def cancel_event(reason: str, turn_id: str = "sess_1-1") -> str:
    return json.dumps(
        {
            "event_id": "evt_cancel_0001",
            "event_type": "speech.cancel.v1",
            "version": 1,
            "occurred_at": "2026-12-14T10:00:00+08:00",
            "trace_id": "trace_cancel_0001",
            "payload": {
                "turn_id": turn_id,
                "session_id": "sess_1",
                "reason": reason,
            },
        }
    )


async def test_stopped_cancel_consumed_and_relayed_once() -> None:
    runtime = build_runtime()
    channel = build_channel()
    raw = cancel_event("stopped")

    consumed = await runtime._handle_client_event(channel, raw)

    assert consumed is True
    assert "sess_1-1" in channel.cancelled
    assert channel.ws.sent == [raw]  # 透传恰好一次，原帧不改写


async def test_interrupted_cancel_not_relayed() -> None:
    runtime = build_runtime()
    channel = build_channel()

    consumed = await runtime._handle_client_event(channel, cancel_event("interrupted"))

    assert consumed is True
    assert "sess_1-1" in channel.cancelled
    assert channel.ws.sent == []  # 对话继续，8765 不应回睡


async def test_stopped_relay_failure_does_not_break_client_session() -> None:
    runtime = build_runtime()
    channel = build_channel(fail=True)

    consumed = await runtime._handle_client_event(channel, cancel_event("stopped"))

    assert consumed is True
    assert "sess_1-1" in channel.cancelled  # 就地消费仍生效


async def test_repeated_stopped_relays_each_time_upstream_idempotent() -> None:
    runtime = build_runtime()
    channel = build_channel()

    await runtime._handle_client_event(channel, cancel_event("stopped"))
    await runtime._handle_client_event(channel, cancel_event("stopped"))

    assert len(channel.ws.sent) == 2  # 8765 _resleep 自带 awake 幂等守卫


async def test_playback_receipt_still_not_relayed() -> None:
    runtime = build_runtime()
    channel = build_channel()
    event: dict[str, Any] = {
        "event_id": "evt_pb_0001",
        "event_type": "speech.playback.v1",
        "version": 1,
        "occurred_at": "2026-12-14T10:00:00+08:00",
        "trace_id": "trace_pb_0001",
        "payload": {
            "turn_id": "sess_1-1",
            "session_id": "sess_1",
            "audio_ref": "tts-local-sess_1-1",
            "started_at": "2026-12-14T09:59:59+08:00",
            "played_ms": 1200,
            "completed": True,
        },
    }

    consumed = await runtime._handle_client_event(channel, json.dumps(event))

    assert consumed is True
    assert channel.ws.sent == []
