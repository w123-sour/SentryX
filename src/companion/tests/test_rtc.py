"""WebRTC 信令测试：offer 协商、ICE 入参、身份限制。

覆盖回归点：`/rtc/ice` 曾把 HTTP 的 dict 直接交给 aiortc，必然 AttributeError 500。
"""

from __future__ import annotations

from aiortc import RTCPeerConnection
from httpx import AsyncClient

from companion.config import get_settings
from companion.security.auth import IdentityType, TokenManager
from companion.security.rbac import scopes_for
from companion.tests.conftest import device_token

CANDIDATE = {
    "candidate": "candidate:1 1 udp 2130706431 127.0.0.1 54321 typ host",
    "sdpMid": "0",
    "sdpMLineIndex": 0,
}


async def _make_offer_sdp() -> str:
    """用 aiortc 生成一份真实的 offer SDP，避免手写假 SDP 掩盖问题。"""
    pc = RTCPeerConnection()
    try:
        pc.createDataChannel("chat")
        await pc.setLocalDescription(await pc.createOffer())
        assert pc.localDescription is not None
        return pc.localDescription.sdp
    finally:
        await pc.close()


def _family_token() -> str:
    settings = get_settings()
    return TokenManager(settings).issue(
        IdentityType.FAMILY,
        "family-1",
        sorted(scopes_for(IdentityType.FAMILY)),
        elder_ids=["elder-1"],
    )


async def test_offer_returns_answer(client: AsyncClient) -> None:
    sdp = await _make_offer_sdp()
    resp = await client.post(
        "/rtc/offer",
        json={"session_id": "sess-offer", "sdp": sdp},
        headers={"Authorization": f"Bearer {device_token()}"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["session_id"] == "sess-offer"
    assert data["sdp"].startswith("v=0")


async def test_ice_candidate_accepted_for_existing_session(client: AsyncClient) -> None:
    """回归：dict candidate 必须被转换成 RTCIceCandidate，否则这里会 500。"""
    sdp = await _make_offer_sdp()
    headers = {"Authorization": f"Bearer {device_token()}"}
    offer = await client.post(
        "/rtc/offer",
        json={"session_id": "sess-ice", "sdp": sdp},
        headers=headers,
    )
    assert offer.status_code == 200

    resp = await client.post(
        "/rtc/ice",
        json={"session_id": "sess-ice", "candidate": CANDIDATE},
    )
    assert resp.status_code == 200
    assert resp.json()["data"]["session_id"] == "sess-ice"


async def test_ice_unknown_session_returns_404(client: AsyncClient) -> None:
    resp = await client.post(
        "/rtc/ice",
        json={"session_id": "nope", "candidate": CANDIDATE},
    )
    assert resp.status_code == 404


async def test_ice_without_media_identity_returns_400(client: AsyncClient) -> None:
    """sdpMid 与 sdpMLineIndex 同时缺失时无法定位媒体行，应是 400 而不是 500。"""
    sdp = await _make_offer_sdp()
    headers = {"Authorization": f"Bearer {device_token()}"}
    await client.post(
        "/rtc/offer",
        json={"session_id": "sess-bad-ice", "sdp": sdp},
        headers=headers,
    )

    resp = await client.post(
        "/rtc/ice",
        json={"session_id": "sess-bad-ice", "candidate": {"candidate": CANDIDATE["candidate"]}},
    )
    assert resp.status_code == 400


async def test_offer_rejects_family_token(client: AsyncClient) -> None:
    """家属没有 elder_id，信令层闸门应拒绝（文档同步为仅 device / staff）。"""
    sdp = await _make_offer_sdp()
    resp = await client.post(
        "/rtc/offer",
        json={"session_id": "sess-family", "sdp": sdp},
        headers={"Authorization": f"Bearer {_family_token()}"},
    )
    assert resp.status_code == 403
