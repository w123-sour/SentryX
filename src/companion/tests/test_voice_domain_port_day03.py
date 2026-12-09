"""VoiceDomainPort 的映射回归：不建网络连接，用假 runtime。"""

from __future__ import annotations

from typing import cast

import pytest

from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError
from companion.voice.api import Candidate, IceIn, OfferIn
from companion.voice.domain_port import VoiceDomainPort
from companion.voice.runtime import SpeechError, SpeechRuntime


class FakeRuntime:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.error: SpeechError | None = None

    async def offer(
        self, device_id: str, binding_version: int | None, sdp: str, session_id: str | None
    ) -> tuple[str, str]:
        self.calls.append(("offer", (device_id, binding_version, sdp, session_id)))
        if self.error is not None:
            raise self.error
        return "sess_1", "v=0\r\n"

    async def ice(self, device_id: str, session_id: str, candidate: dict[str, object]) -> None:
        self.calls.append(("ice", (device_id, session_id, candidate)))
        if self.error is not None:
            raise self.error

    async def close(self, device_id: str, session_id: str) -> bool:
        self.calls.append(("close", (device_id, session_id)))
        return True


def _device() -> AuthContext:
    return AuthContext(
        actor_id="pad_1",
        role="device",
        device_id="pad_1",
        room_id="room_1",
        elder_id=None,
        binding_version=3,
        identity_mode="generic",
    )


def _port(fake: FakeRuntime) -> VoiceDomainPort:
    return VoiceDomainPort(cast(SpeechRuntime, fake))


async def test_offer_returns_answer() -> None:
    fake = FakeRuntime()
    out = await _port(fake).execute(
        "rtc_offer", _device(), {"body": OfferIn(sdp="v=0", type="offer")}
    )
    assert out == {"session_id": "sess_1", "sdp": "v=0\r\n", "type": "answer"}


async def test_ice_passes_candidate() -> None:
    fake = FakeRuntime()
    body = IceIn(
        session_id="sess_1",
        candidate=Candidate(candidate="candidate:1", sdpMid="0", sdpMLineIndex=0),
    )
    out = await _port(fake).execute("rtc_ice", _device(), {"body": body})
    assert out == {"session_id": "sess_1", "accepted": True}
    assert fake.calls[0][0] == "ice"


async def test_close_is_idempotent() -> None:
    fake = FakeRuntime()
    out = await _port(fake).execute("rtc_close", _device(), {"session_id": "sess_1"})
    assert out == {"session_id": "sess_1", "closed": True}


async def test_upload_is_not_wired() -> None:
    with pytest.raises(ContractError) as exc:
        await _port(FakeRuntime()).execute("upload_audio", _device(), {})
    assert exc.value.status_code == 503
    assert exc.value.code == "SPEECH_UPLOAD_NOT_WIRED"


async def test_speech_error_maps_to_status() -> None:
    fake = FakeRuntime()
    fake.error = SpeechError("RTC_BUSY", "该设备已有待完成的协商")
    with pytest.raises(ContractError) as exc:
        await _port(fake).execute(
            "rtc_offer", _device(), {"body": OfferIn(sdp="v=0", type="offer")}
        )
    assert exc.value.status_code == 409
    assert exc.value.code == "RTC_BUSY"


async def test_non_device_is_forbidden() -> None:
    actor = AuthContext(
        actor_id="fam_1",
        role="family",
        elder_id="elder_1",
        binding_version=None,
        identity_mode="verified",
    )
    with pytest.raises(ContractError) as exc:
        await _port(FakeRuntime()).execute("rtc_close", actor, {"session_id": "sess_1"})
    assert exc.value.status_code == 403
    assert exc.value.code == "VOICE_FORBIDDEN"
