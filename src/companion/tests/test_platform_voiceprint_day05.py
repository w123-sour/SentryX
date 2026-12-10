"""Day05 U4 装配面：候选下发、四档判定兑现、证据白名单。

覆盖成员 1 负责的三件事：
1. authorizer.candidates_for / voiceprint_candidates 只认服务端 device_id；
2. speaker_match → 待提升结论 → 下一次已鉴权请求才提升（换绑/低分/未知 token 一律不提升）；
3. 语音证据 JSONL 不落 elder_id、姓名、房间号与原文。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from companion.config import Settings
from companion.contracts.ports import AuthContext, DeviceLoginIn
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.evidence import SpeechEvidenceWriter
from companion.platform.speaker_state import CandidateBook, PendingPromotionStore
from companion.platform.store import PlatformStore

ROOT = Path(__file__).resolve().parents[3]
SECRET = "unit-test-ref-secret"


async def _login(
    authorizer: PlatformAuthorizer, device_id: str, token: str
) -> tuple[str, AuthContext]:
    out = await authorizer.login_device(
        DeviceLoginIn(device_id=device_id, registration_token=token)
    )
    assert out is not None
    actor = await authorizer.authenticate(out.access_token)
    assert actor is not None
    return out.access_token, actor


def _authorizer(
    store: PlatformStore,
    *,
    secret: str = SECRET,
    pending: PendingPromotionStore | None = None,
) -> PlatformAuthorizer:
    return PlatformAuthorizer(store, voiceprint_ref_secret=secret, pending=pending)


@pytest.mark.asyncio
async def test_candidates_for_follows_room_occupants() -> None:
    """候选只来自服务端 device_id → 房间：双人间两人、单人间一人、未绑定为空。"""
    store = PlatformStore()
    authorizer = _authorizer(store)
    _, double_actor = await _login(authorizer, "pad_demo_02", "reg-pad-02")
    _, single_actor = await _login(authorizer, "pad_demo_01", "reg-pad-01")

    assert await authorizer.candidates_for(double_actor) == ["elder_demo_b", "elder_demo_c"]
    assert await authorizer.candidates_for(single_actor) == ["elder_demo_a"]
    # 非设备身份拿不到候选
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")
    assert await authorizer.candidates_for(staff) == []


@pytest.mark.asyncio
async def test_voiceprint_candidates_issued_for_double_room() -> None:
    """双人间下发两个候选：token 只给 companion，ref 给语音侧，且同会话内稳定。"""
    store = PlatformStore()
    authorizer = _authorizer(store)
    _, actor = await _login(authorizer, "pad_demo_02", "reg-pad-02")

    first = await authorizer.voiceprint_candidates(actor)
    second = await authorizer.voiceprint_candidates(actor)

    assert len(first) == 2
    assert first == second, "同会话重复下发必须复用 token，否则 8766 侧的 ref 对不上"
    for item in first:
        assert item["token"].startswith("cnd_") and len(item["token"]) == 28
        assert item["voiceprint_ref"].startswith("vpr_") and len(item["voiceprint_ref"]) == 28


@pytest.mark.asyncio
async def test_voiceprint_candidates_skip_when_locked_or_single_room() -> None:
    """单人间登录即 verified，或候选不足两人时不下发候选（不做无意义的比对）。"""
    store = PlatformStore()
    authorizer = _authorizer(store)
    _, single_actor = await _login(authorizer, "pad_demo_01", "reg-pad-01")
    assert single_actor.identity_mode == "verified"
    assert await authorizer.voiceprint_candidates(single_actor) == []

    unbound = AuthContext(
        actor_id="pad_demo_03",
        role="device",
        device_id="pad_demo_03",
        identity_mode="generic",
    )
    assert await authorizer.voiceprint_candidates(unbound) == []


@pytest.mark.asyncio
async def test_voiceprint_candidates_fail_closed_without_secret() -> None:
    """缺 VOICEPRINT_REF_SECRET 时整体关闭：不派生 vpr_，也不下发 token。"""
    store = PlatformStore()
    authorizer = _authorizer(store, secret="")
    _, actor = await _login(authorizer, "pad_demo_02", "reg-pad-02")
    assert await authorizer.voiceprint_candidates(actor) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("similarity", "expected_mode", "expect_promotion"),
    [
        (0.95, "verified", True),
        (0.72, "confirm", True),
        (0.66, "candidate", False),
        (0.5, "generic", False),
    ],
)
async def test_speaker_match_thresholds_and_promotion(
    similarity: float, expected_mode: str, expect_promotion: bool
) -> None:
    """四档阈值：只有 verified/confirm 留下待提升结论，且下一次请求才真正提升。"""
    store = PlatformStore()
    authorizer = _authorizer(store)
    token, actor = await _login(authorizer, "pad_demo_02", "reg-pad-02")
    candidates = await authorizer.voiceprint_candidates(actor)
    target = candidates[0]["token"]

    decision = await authorizer.on_speaker_match("pad_demo_02", target, similarity)
    assert decision.mode == expected_mode

    promoted = await authorizer.authenticate(token)
    assert promoted is not None
    if expect_promotion:
        assert promoted.identity_mode == "verified"
        assert promoted.elder_id == "elder_demo_b"
    else:
        assert promoted.identity_mode == "generic"
        assert promoted.elder_id is None


@pytest.mark.asyncio
async def test_speaker_match_unknown_token_stays_generic() -> None:
    """伪造/过期 token 解析不出 elder_id：判定 generic，且不会留下任何待提升结论。"""
    store = PlatformStore()
    authorizer = _authorizer(store)
    token, actor = await _login(authorizer, "pad_demo_02", "reg-pad-02")
    await authorizer.voiceprint_candidates(actor)

    decision = await authorizer.on_speaker_match("pad_demo_02", "cnd_" + "0" * 24, 0.99)
    assert decision.mode == "generic"
    assert decision.reason == "unknown_token"

    still = await authorizer.authenticate(token)
    assert still is not None and still.identity_mode == "generic"


@pytest.mark.asyncio
async def test_pending_dropped_when_binding_version_changes() -> None:
    """待提升结论绑在绑定版本上：换绑后旧结论不得复活，已下发 token 也不能解析。"""
    store = PlatformStore()
    pending = PendingPromotionStore()
    authorizer = _authorizer(store, pending=pending)
    token, actor = await _login(authorizer, "pad_demo_02", "reg-pad-02")
    candidates = await authorizer.voiceprint_candidates(actor)
    assert candidates

    pending.put(
        "pad_demo_02",
        elder_id="elder_demo_b",
        mode="verified",
        confidence=0.97,
        binding_version=999,
    )
    current = await authorizer.authenticate(token)
    assert current is not None
    assert current.identity_mode == "generic", "绑定版本不一致时必须丢弃结论"
    assert pending.take("pad_demo_02", current.binding_version) is None

    authorizer.clear_device_identity("pad_demo_02")
    assert authorizer._candidates.mapping("pad_demo_02") == {}


@pytest.mark.asyncio
async def test_promotion_refused_when_elder_not_in_room() -> None:
    """结论里的 elder_id 若不在本房间候选内，promote_device_identity 拒绝，仍留 generic。"""
    store = PlatformStore()
    pending = PendingPromotionStore()
    authorizer = _authorizer(store, pending=pending)
    token, actor = await _login(authorizer, "pad_demo_02", "reg-pad-02")
    pending.put(
        "pad_demo_02",
        elder_id="elder_demo_a",
        mode="verified",
        confidence=0.99,
        binding_version=actor.binding_version,
    )
    after = await authorizer.authenticate(token)
    assert after is not None and after.identity_mode == "generic"


def test_candidate_book_isolates_devices() -> None:
    """token 本按设备分桶：跨设备解析不到，换绑版本整桶作废。"""
    book = CandidateBook()
    issued = book.issue("pad_demo_02", 1, ["elder_demo_b", "elder_demo_c"])
    assert len(issued) == 2
    assert book.mapping("pad_demo_01") == {}
    assert book.issue("pad_demo_02", 2, ["elder_demo_b"]) != issued


@pytest.mark.asyncio
async def test_evidence_writer_drops_identity_and_text(tmp_path: Path) -> None:
    """证据只留定位字段与文本长度：elder_id、姓名、房间号、原文一个都不许落盘。"""
    writer = SpeechEvidenceWriter(tmp_path)
    await writer.write(
        {
            "event_type": "speech.transcript.v1",
            "event_id": "evt_1",
            "trace_id": "trace-1",
            "device_id": "pad_demo_02",
            "turn_id": "turn-1",
            "text": "我血压有点高",
            "elder_id": "elder_demo_b",
            "name": "李爷爷",
            "room_id": "room_b",
            "is_final": True,
        }
    )
    record = json.loads((tmp_path / "transcript.jsonl").read_text(encoding="utf-8").strip())
    assert record["device_id"] == "pad_demo_02"
    assert record["trace_id"] == "trace-1"
    assert record["text_chars"] == len("我血压有点高")
    for forbidden in ("elder_id", "name", "room_id", "text"):
        assert forbidden not in record


@pytest.mark.asyncio
async def test_evidence_writer_disabled_on_empty_dir(tmp_path: Path) -> None:
    """目录留空 = 证据整体关闭，不产生任何文件。"""
    writer = SpeechEvidenceWriter("")
    assert writer.enabled is False
    await writer.write({"event_type": "speech.playback.v1", "device_id": "pad_demo_02"})
    assert list(tmp_path.iterdir()) == []


def test_env_example_documents_voiceprint_settings() -> None:
    """.env.example 必须登记声纹五字段，否则新环境照抄模板也开不了声纹。"""
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in (
        "VOICEPRINT_BASE_URL",
        "VOICEPRINT_INTERNAL_TOKEN",
        "VOICEPRINT_MODEL_PATH",
        "VOICEPRINT_REF_SECRET",
        "SPEECH_EVIDENCE_DIR",
    ):
        assert f"{key}=" in example


def test_voiceprint_token_must_be_independent() -> None:
    """VOICEPRINT_INTERNAL_TOKEN 不回落 SPEECH_INTERNAL_TOKEN：语音服务无权调声纹服务。"""
    settings = Settings(_env_file=None, speech_internal_token="dev-token")
    assert settings.voiceprint_internal_token == ""
    assert settings.voiceprint_base_url == "http://127.0.0.1:8766"
    assert settings.speech_evidence_dir == "var/evidence"


def test_auth_context_still_rejects_mode_mismatch() -> None:
    """兜底：提升路径不得构造出「有 elder_id 却写 generic」这类非法上下文。"""
    with pytest.raises(ValidationError):
        AuthContext(
            actor_id="pad_demo_02",
            role="device",
            elder_id="elder_demo_b",
            identity_mode="generic",
        )
