"""U4-B 声纹接线：speaker_match 只在 companion 内部消费，绝不下发平板。"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest
from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect
from websockets.sync.server import serve

from companion.contracts.ports import AuthContext
from companion.voice.runtime import DeviceChannel, SpeechConfig, SpeechRuntime

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "voice_signaling_service.py"
PCM_3S = b"\x00\x00" * 24000


class _Upstream:
    """最小上游：按顺序吐帧，记录 companion 发来的帧。"""

    def __init__(self, frames: list[dict[str, Any]]) -> None:
        self._frames = [json.dumps(frame) for frame in frames]
        self.sent: list[str] = []

    def __aiter__(self) -> _Upstream:
        return self

    async def __anext__(self) -> str:
        if not self._frames:
            raise StopAsyncIteration
        return self._frames.pop(0)

    async def send(self, raw: str) -> None:
        self.sent.append(raw)

    async def close(self) -> None:
        return None


class _Pad:
    """平板 WS 替身：记录下发帧，用于验证内部帧没有泄漏。"""

    def __init__(self) -> None:
        self.frames: list[str] = []

    async def send_text(self, raw: str) -> None:
        self.frames.append(raw)

    async def close(self, code: int = 1000) -> None:
        return None


class _Socket:
    """FastAPI WebSocket 替身：accept 后立即断开。"""

    def __init__(self) -> None:
        self.accepted = False
        self.closed: int | None = None

    async def accept(self) -> None:
        self.accepted = True

    async def receive_text(self) -> str:
        raise WebSocketDisconnect(1000)

    async def close(self, code: int = 1000) -> None:
        self.closed = code


@pytest.fixture
def signaling_server() -> Iterator[tuple[int, list[dict[str, Any]]]]:
    """最小上游信令：只回 login_ok，记录 companion 发来的全部帧。"""
    received: list[dict[str, Any]] = []

    def handler(socket: Any) -> None:
        for raw in socket:
            msg = json.loads(raw)
            received.append(msg)
            if msg.get("type") == "login":
                socket.send(json.dumps({"type": "login_ok", "uid": msg["device_code"]}))

    server = serve(handler, "127.0.0.1", 0)
    port = server.socket.getsockname()[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield port, received
    server.shutdown()


def _actor() -> AuthContext:
    return AuthContext(
        actor_id="pad_01",
        role="device",
        device_id="pad_01",
        binding_version=1,
        identity_mode="generic",
    )


def _channel(upstream: _Upstream, pad: _Pad) -> DeviceChannel:
    return DeviceChannel(
        device_id="pad_01",
        uid="pad_01",
        binding_version=1,
        session_id="sess_test",
        ws=upstream,
        client=cast(WebSocket, pad),
    )


def _match_frame(
    similarity: Any, token: str = "cnd_" + "0" * 24, session_id: str = "sess_test"
) -> dict[str, Any]:
    return {
        "type": "speaker_match",
        "device_id": "pad_01",
        "session_id": session_id,
        "candidate_token": token,
        "similarity": similarity,
        "model_version": "fixed-sha256-192",
    }


async def test_speaker_match_forwarded_to_hook_without_leaking() -> None:
    frames: list[dict[str, Any]] = []

    async def on_speaker(frame: dict[str, Any]) -> None:
        frames.append(frame)

    runtime = SpeechRuntime(
        SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="t"),
        on_speaker=on_speaker,
    )
    pad = _Pad()
    channel = _channel(_Upstream([_match_frame(0.93)]), pad)

    await runtime._read(channel)

    assert frames == [
        {
            "device_id": "pad_01",
            "session_id": "sess_test",
            "candidate_token": "cnd_" + "0" * 24,
            "similarity": 0.93,
            "model_version": "fixed-sha256-192",
        }
    ]
    assert pad.frames == []
    await runtime.aclose()


async def test_speaker_match_foreign_session_and_bad_payload_ignored() -> None:
    frames: list[dict[str, Any]] = []

    async def on_speaker(frame: dict[str, Any]) -> None:
        frames.append(frame)

    runtime = SpeechRuntime(
        SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="t"),
        on_speaker=on_speaker,
    )
    pad = _Pad()
    upstream = _Upstream(
        [
            _match_frame(0.99, session_id="sess_other"),
            _match_frame("high"),
            {"type": "speaker_match", "session_id": "sess_test"},
        ]
    )
    channel = _channel(upstream, pad)

    await runtime._read(channel)

    assert frames == []
    assert pad.frames == []
    await runtime.aclose()


async def test_serve_sends_candidates_frame(
    signaling_server: tuple[int, list[dict[str, Any]]],
) -> None:
    port, received = signaling_server
    runtime = SpeechRuntime(
        SpeechConfig(signaling_url=f"ws://127.0.0.1:{port}", internal_token="test")
    )
    candidates = [
        {"token": "cnd_" + "0" * 24, "voiceprint_ref": "vpr_" + "0" * 24},
        {"token": "cnd_" + "1" * 24, "voiceprint_ref": "vpr_" + "1" * 24},
    ]
    socket = _Socket()

    await runtime.serve(cast(WebSocket, socket), _actor(), candidates=candidates)

    frames = [msg for msg in received if msg.get("type") == "candidates"]
    assert socket.accepted is True
    assert frames and frames[0]["candidates"] == candidates
    assert frames[0]["device_id"] == "pad_01"
    assert str(frames[0]["session_id"]).startswith("sess_")
    await runtime.aclose()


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


def _signaling_service(voiceprint_url: str = "", voiceprint_token: str = "") -> Any:
    module = _load_signaling()
    return module.SignalingService(
        "ws://127.0.0.1:10096",
        True,
        "internal-token",
        set(),
        voiceprint_url=voiceprint_url,
        voiceprint_token=voiceprint_token,
    )


def test_candidate_pairs_drop_malformed_items() -> None:
    service = _signaling_service()
    token = "cnd_" + "0" * 24
    ref = "vpr_" + "0" * 24

    pairs = service._candidate_pairs(
        {
            "candidates": [
                {"token": token, "voiceprint_ref": ref},
                {"token": "bad", "voiceprint_ref": "x"},
                "junk",
            ]
        }
    )

    assert pairs == {token: ref}


def test_maybe_match_skips_single_candidate_and_missing_url() -> None:
    module = _load_signaling()
    single = module.Session(
        device_code="pad_01",
        pc=object(),
        asr=object(),
        candidates={"cnd_" + "0" * 24: "vpr_" + "0" * 24},
        pcm_tail=bytearray(PCM_3S),
    )
    _signaling_service("http://127.0.0.1:8766", "stage-token")._maybe_match(single, None)
    assert single.matched is False

    two = module.Session(
        device_code="pad_01",
        pc=object(),
        asr=object(),
        candidates={
            "cnd_" + "0" * 24: "vpr_" + "0" * 24,
            "cnd_" + "1" * 24: "vpr_" + "1" * 24,
        },
        pcm_tail=bytearray(PCM_3S),
    )
    _signaling_service()._maybe_match(two, None)
    assert two.matched is False
