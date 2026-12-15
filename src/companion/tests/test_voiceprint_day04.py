"""U4-A 声纹接口：四档阈值、稳定伪名、候选注册表与 8766 服务闭环。"""

from __future__ import annotations

import base64
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import httpx
import pytest

from companion.voice.speaker import (
    CandidateRegistry,
    SpeakerMatch,
    decide_identity,
    derive_voiceprint_ref,
)

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "voiceprint_service.py"
TOKENS = {"cnd_a": "elder_a", "cnd_b": "elder_b"}
PCM_A = b"\x01\x00" * 24000
PCM_B = b"\x02\x00" * 24000
HEADERS = {"Authorization": "Bearer dev-token"}
CANDIDATE_TOKEN = "cnd_" + "1" * 24


def _load_service() -> ModuleType:
    existing = sys.modules.get("voiceprint_service")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("voiceprint_service", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["voiceprint_service"] = module
    spec.loader.exec_module(module)
    return module


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _match_body(pcm: bytes, ref: str) -> dict[str, object]:
    return {
        "pcm_b64": _b64(pcm),
        "candidates": [{"token": CANDIDATE_TOKEN, "voiceprint_ref": ref}],
    }


def test_lock_threshold() -> None:
    decision = decide_identity(SpeakerMatch("cnd_a", 0.75), TOKENS)
    assert decision.mode == "verified"
    assert decision.elder_id == "elder_a"


def test_confirm_threshold() -> None:
    decision = decide_identity(SpeakerMatch("cnd_a", 0.70), TOKENS)
    assert decision.mode == "confirm"
    assert decision.elder_id == "elder_a"


def test_candidate_does_not_expose_elder() -> None:
    decision = decide_identity(SpeakerMatch("cnd_a", 0.65), TOKENS)
    assert decision.mode == "candidate"
    assert decision.elder_id is None


def test_below_threshold_is_generic() -> None:
    assert decide_identity(SpeakerMatch("cnd_a", 0.6499), TOKENS).mode == "generic"


def test_unknown_token_is_generic() -> None:
    decision = decide_identity(SpeakerMatch("cnd_x", 0.99), TOKENS)
    assert decision.mode == "generic"
    assert decision.reason == "unknown_token"


def test_no_match_is_generic() -> None:
    assert decide_identity(None, TOKENS).mode == "generic"


def test_invalid_similarity_rejected() -> None:
    with pytest.raises(ValueError):
        SpeakerMatch("cnd_a", 1.2)


def test_registry_is_opaque_and_reversible() -> None:
    registry = CandidateRegistry()
    first = registry.issue("elder_a")
    assert first == registry.issue("elder_a")
    assert first != registry.issue("elder_b")
    assert "elder_a" not in first
    assert registry.resolve(first) == "elder_a"
    registry.clear()
    assert registry.resolve(first) is None


def test_registry_limit() -> None:
    registry = CandidateRegistry(limit=1)
    registry.issue("elder_a")
    with pytest.raises(ValueError):
        registry.issue("elder_b")


def test_ref_is_stable_and_secret_bound() -> None:
    first = derive_voiceprint_ref("secret", "elder_a")
    assert first == derive_voiceprint_ref("secret", "elder_a")
    assert first != derive_voiceprint_ref("other", "elder_a")
    assert first.startswith("vpr_")
    assert "elder" not in first
    with pytest.raises(ValueError):
        derive_voiceprint_ref("", "elder_a")


async def test_service_round_trip() -> None:
    service = _load_service()
    # 注入纯内存存储：本用例验接口闭环，Redis 持久化另有 test_voiceprint_redis_store
    app = service.create_app("dev-token", store=service.VectorStore())
    ref = derive_voiceprint_ref("secret", "elder_a")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://vpr") as client:
        health = await client.get("/health")
        # 门禁只认 status；模型版本在 enroll/match 响应里
        assert health.json() == {"status": "ok"}
        enrolled = await client.post(
            "/internal/speaker/enroll",
            json={"pcm_b64": _b64(PCM_A), "voiceprint_ref": ref},
            headers=HEADERS,
        )
        assert enrolled.status_code == 200
        matched = await client.post(
            "/internal/speaker/match", json=_match_body(PCM_A, ref), headers=HEADERS
        )
        assert matched.json()["similarity"] >= 0.99
        stranger = await client.post(
            "/internal/speaker/match", json=_match_body(PCM_B, ref), headers=HEADERS
        )
        assert stranger.json() is None
        deleted = await client.delete(f"/internal/speaker/{ref}", headers=HEADERS)
        assert deleted.json() == {"deleted": True}


async def test_service_requires_token() -> None:
    service = _load_service()
    app = service.create_app("dev-token", store=service.VectorStore())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://vpr") as client:
        response = await client.post(
            "/internal/speaker/match",
            json=_match_body(PCM_A, derive_voiceprint_ref("secret", "x")),
        )
        assert response.status_code == 401
