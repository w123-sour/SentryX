"""G3/G4 来电未决回放与过期语义（Day06 六样例前置）。

- push 成功记住未决来电；响铃中断线重连按原 call_id 回放；
- 回执（call_id 匹配）清未决，终态重连不重响；迟到旧回执不误清新来电；
- expires_at 已过：push 不下发、重连不回放；
- 换绑/撤销清未决，旧长者的来电不能回放给新绑定的人。
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect
from websockets.sync.server import serve

from companion.contracts.ports import AuthContext
from companion.voice.runtime import SpeechConfig, SpeechRuntime


class _Pad:
    """平板 WS 替身：记录下发帧。"""

    def __init__(self) -> None:
        self.frames: list[dict[str, Any]] = []

    async def send_text(self, raw: str) -> None:
        self.frames.append(json.loads(raw))

    async def close(self, code: int = 1000) -> None:
        return None


class _Socket:
    """FastAPI WebSocket 替身：accept 后记录回放帧，随即断开。"""

    def __init__(self) -> None:
        self.accepted = False
        self.sent: list[dict[str, Any]] = []

    async def accept(self) -> None:
        self.accepted = True

    async def send_text(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def receive_text(self) -> str:
        raise WebSocketDisconnect(1000)

    async def close(self, code: int = 1000) -> None:
        return None


@pytest.fixture
def signaling_server() -> Iterator[int]:
    def handler(socket: Any) -> None:
        for raw in socket:
            msg = json.loads(raw)
            if msg.get("type") == "login":
                socket.send(json.dumps({"type": "login_ok"}))

    server = serve(handler, "127.0.0.1", 0)
    port = server.socket.getsockname()[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield port
    server.shutdown()


def _actor(binding_version: int = 1) -> AuthContext:
    return AuthContext(
        actor_id="pad_01",
        role="device",
        device_id="pad_01",
        binding_version=binding_version,
        identity_mode="generic",
    )


def _call_event(call_id: str = "call_01", *, expires_in_s: float = 60) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "event_id": f"evt_{call_id}",
        "event_type": "call.requested.v1",
        "version": 1,
        "occurred_at": now.isoformat(),
        "trace_id": "trace_test",
        "payload": {
            "call_id": call_id,
            "device_id": "pad_01",
            "purpose": "medication",
            "reference_id": "reminder_01",
            "expires_at": (now + timedelta(seconds=expires_in_s)).isoformat(),
        },
    }


def _response_event(call_id: str, status: str = "accepted") -> dict[str, Any]:
    return {
        "event_id": f"evt_resp_{call_id}",
        "event_type": "call.response.v1",
        "version": 1,
        "occurred_at": datetime.now(UTC).isoformat(),
        "trace_id": "trace_test",
        "payload": {"call_id": call_id, "status": status},
    }


def _runtime(port: int) -> SpeechRuntime:
    return SpeechRuntime(
        SpeechConfig(signaling_url=f"ws://127.0.0.1:{port}", internal_token="test")
    )


async def test_push_stores_pending_and_replays_on_reconnect(signaling_server: int) -> None:
    runtime = _runtime(signaling_server)
    channel = await runtime._ensure_channel("pad_01", 1)
    pad = _Pad()
    channel.client = cast(WebSocket, pad)

    event = _call_event()
    assert await runtime.push_event("pad_01", event) is True
    assert pad.frames == [event]

    # 响铃中断线重连：原 call_id / event_id 回放
    channel.client = None
    socket = _Socket()
    await runtime.serve(cast(WebSocket, socket), _actor())
    assert socket.sent == [event]
    await runtime.aclose()


async def test_response_clears_pending_no_replay(signaling_server: int) -> None:
    runtime = _runtime(signaling_server)
    channel = await runtime._ensure_channel("pad_01", 1)
    channel.client = cast(WebSocket, _Pad())
    await runtime.push_event("pad_01", _call_event())

    assert await runtime._handle_client_event(channel, json.dumps(_response_event("call_01")))
    assert "pad_01" not in runtime._pending_calls

    socket = _Socket()
    await runtime.serve(cast(WebSocket, socket), _actor())
    assert socket.sent == []  # 终态复用不重响
    await runtime.aclose()


async def test_mismatched_response_keeps_pending(signaling_server: int) -> None:
    runtime = _runtime(signaling_server)
    channel = await runtime._ensure_channel("pad_01", 1)
    channel.client = cast(WebSocket, _Pad())
    await runtime.push_event("pad_01", _call_event("call_new"))

    # 迟到的旧回执不能误清新一轮来电
    await runtime._handle_client_event(channel, json.dumps(_response_event("call_old")))
    assert "pad_01" in runtime._pending_calls

    socket = _Socket()
    await runtime.serve(cast(WebSocket, socket), _actor())
    assert [e["payload"]["call_id"] for e in socket.sent] == ["call_new"]
    await runtime.aclose()


async def test_expired_push_dropped(signaling_server: int) -> None:
    runtime = _runtime(signaling_server)
    channel = await runtime._ensure_channel("pad_01", 1)
    pad = _Pad()
    channel.client = cast(WebSocket, pad)

    assert await runtime.push_event("pad_01", _call_event(expires_in_s=-5)) is False
    assert pad.frames == []
    assert "pad_01" not in runtime._pending_calls
    await runtime.aclose()


async def test_expired_pending_not_replayed(signaling_server: int) -> None:
    runtime = _runtime(signaling_server)
    channel = await runtime._ensure_channel("pad_01", 1)
    channel.client = cast(WebSocket, _Pad())
    await runtime.push_event("pad_01", _call_event(expires_in_s=0.05))
    await asyncio.sleep(0.1)

    channel.client = None
    socket = _Socket()
    await runtime.serve(cast(WebSocket, socket), _actor())
    assert socket.sent == []
    assert "pad_01" not in runtime._pending_calls
    await runtime.aclose()


async def test_binding_change_clears_pending(signaling_server: int) -> None:
    runtime = _runtime(signaling_server)
    channel = await runtime._ensure_channel("pad_01", 1)
    channel.client = cast(WebSocket, _Pad())
    await runtime.push_event("pad_01", _call_event())

    # 换绑后重连：旧长者的未决来电不能回放给新绑定的人
    socket = _Socket()
    await runtime.serve(cast(WebSocket, socket), _actor(binding_version=2))
    assert socket.sent == []
    assert "pad_01" not in runtime._pending_calls
    await runtime.aclose()


async def test_close_device_clears_pending(signaling_server: int) -> None:
    runtime = _runtime(signaling_server)
    channel = await runtime._ensure_channel("pad_01", 1)
    channel.client = cast(WebSocket, _Pad())
    await runtime.push_event("pad_01", _call_event())

    await runtime.close_device("pad_01")
    assert "pad_01" not in runtime._pending_calls

    socket = _Socket()
    await runtime.serve(cast(WebSocket, socket), _actor())
    assert socket.sent == []
    await runtime.aclose()
