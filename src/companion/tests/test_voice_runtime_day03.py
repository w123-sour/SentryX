"""Day03 语音运行时测试：Fake WS 服务端，不依赖 Docker 与课堂工程。"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from websockets.sync.server import serve

from companion.voice.runtime import DeviceChannel, SpeechConfig, SpeechError, SpeechRuntime


@pytest.fixture
def signaling_server() -> Iterator[tuple[int, list[dict[str, Any]]]]:
    """最小课堂信令：login_ok、invite/offer 回 answer、candidate 回显。"""
    received: list[dict[str, Any]] = []

    def handler(socket: Any) -> None:
        for raw in socket:
            msg = json.loads(raw)
            received.append(msg)
            if msg.get("type") == "login":
                socket.send(json.dumps({"type": "login_ok", "uid": msg["device_code"]}))
            elif msg.get("type") == "offer":
                socket.send(json.dumps({"type": "answer", "sdp": "v=0 answer"}))
            elif msg.get("type") == "candidate":
                socket.send(json.dumps({"type": "candidate", "candidate": msg["candidate"]}))

    server = serve(handler, "127.0.0.1", 0)
    port = server.socket.getsockname()[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield port, received
    server.shutdown()


@pytest.mark.asyncio
async def test_aclose_without_connect() -> None:
    """构造后从未建连也必须安全、幂等；不触发任何网络动作。"""
    runtime = SpeechRuntime(SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test"))
    await runtime.aclose()
    await runtime.aclose()


@pytest.mark.asyncio
async def test_offer_and_candidate(
    signaling_server: tuple[int, list[dict[str, Any]]],
) -> None:
    port, received = signaling_server
    runtime = SpeechRuntime(
        SpeechConfig(
            signaling_url=f"ws://127.0.0.1:{port}",
            internal_token="test",
            tls_insecure=True,
        )
    )
    session_id, answer = await runtime.offer("pad_01", 1, "v=0 offer", None)
    assert session_id.startswith("sess_")
    assert answer == "v=0 answer"
    await runtime.ice("pad_01", session_id, {"candidate": "candidate:1", "sdpMid": "0"})
    await asyncio.sleep(0.05)
    assert any(msg.get("type") == "candidate" for msg in received)
    assert await runtime.close("pad_01", session_id) is True
    assert await runtime.close("pad_01", session_id) is True  # 幂等
    await runtime.aclose()


@pytest.mark.asyncio
async def test_session_owner_isolation(
    signaling_server: tuple[int, list[dict[str, Any]]],
) -> None:
    port, _ = signaling_server
    runtime = SpeechRuntime(
        SpeechConfig(signaling_url=f"ws://127.0.0.1:{port}", internal_token="test")
    )
    session_id, _ = await runtime.offer("pad_01", 1, "v=0 offer", None)
    with pytest.raises(SpeechError) as exc:
        await runtime.ice("pad_02", session_id, {"candidate": "x", "sdpMid": "0"})
    assert exc.value.code == "SESSION_NOT_FOUND"
    await runtime.aclose()


@pytest.mark.asyncio
async def test_binding_version_forces_new_channel(
    signaling_server: tuple[int, list[dict[str, Any]]],
) -> None:
    port, received = signaling_server
    runtime = SpeechRuntime(
        SpeechConfig(signaling_url=f"ws://127.0.0.1:{port}", internal_token="test")
    )
    first, _ = await runtime.offer("pad_01", 1, "v=0 offer", None)
    second, _ = await runtime.offer("pad_01", 2, "v=0 offer", None)
    assert first != second
    assert sum(1 for msg in received if msg.get("type") == "login") == 2
    await runtime.aclose()


@pytest.mark.asyncio
async def test_transcript_turn_id_sharing() -> None:
    """同一句的 partial 与 final 共用 turn_id；final 后新句自增。"""
    events: list[dict[str, Any]] = []

    async def collect(event: dict[str, Any]) -> None:
        events.append(event)

    runtime = SpeechRuntime(
        SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test"),
        on_transcript=collect,
    )
    channel = DeviceChannel(
        device_id="pad_01",
        uid="pad_01",
        binding_version=1,
        session_id="sess_test",
        ws=object(),
    )
    channel.trace_id = "trace_test"
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_partial", "text": "我还没"}
    )
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_final", "text": "我还没吃药。"}
    )
    await runtime._emit_transcript(
        channel, {"type": "call_text", "kind": "asr_final", "text": "晚上八点。"}
    )
    kinds = [event["payload"]["kind"] for event in events]
    turn_ids = [event["payload"]["turn_id"] for event in events]
    assert kinds == ["partial", "final", "final"]
    assert turn_ids == ["sess_test-1", "sess_test-1", "sess_test-2"]
    await runtime.aclose()
