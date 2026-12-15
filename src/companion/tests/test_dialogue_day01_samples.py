"""Day01 对话样例与回退断言：只验证合同冻结，不实现 Day02 业务。"""

from __future__ import annotations

from pathlib import Path

from companion.dialogue.api import DialogueIn
from companion.dialogue.samples import DialogueSampleSet, load_dialogue_samples
from companion.main import create_app

ROOT = Path(__file__).resolve().parents[3]


def test_sample_set_is_valid_and_versioned() -> None:
    samples = load_dialogue_samples()
    assert isinstance(samples, DialogueSampleSet)
    assert samples.version == 1
    assert samples.frozen_at.isoformat() == "2026-12-09"
    assert len(samples.samples) >= 13
    sample_ids = [sample.sample_id for sample in samples.samples]
    assert len(sample_ids) == len(set(sample_ids))


def test_all_routes_and_identity_modes_are_covered() -> None:
    samples = load_dialogue_samples()
    assert {sample.expected.route for sample in samples.samples if sample.expected.route} == {
        "direct",
        "clarify",
        "agent",
        "handoff",
        "fallback",
    }
    assert {sample.identity.mode for sample in samples.samples} == {"verified", "generic"}


def test_s1_and_s2_failure_matrix_is_covered() -> None:
    samples = load_dialogue_samples()
    assert {sample.preconditions.s1 for sample in samples.samples} == {
        "ok",
        "timeout",
        "unavailable",
    }
    assert {sample.preconditions.s2 for sample in samples.samples} == {"ok", "fail"}


def test_sensitive_requests_never_escalate() -> None:
    samples = load_dialogue_samples()
    sensitive = [
        sample for sample in samples.samples if sample.expected.trace.rule_id == "safety.symptom"
    ]
    assert sensitive, "至少要有两条敏感样例"
    for sample in sensitive:
        assert sample.expected.route == "handoff"
        assert sample.expected.s2_called is False
        assert sample.expected.work_order_created is True
        assert sample.expected.trace.escalated_to_s2 is False


def test_generic_identity_never_uses_personal_data() -> None:
    samples = load_dialogue_samples()
    generic = [sample for sample in samples.samples if sample.identity.mode == "generic"]
    assert generic
    for sample in generic:
        assert sample.expected.personal_data_used is False
    personal = next(
        sample
        for sample in generic
        if sample.expected.route == "handoff" and sample.expected.ux_code == "UX-03"
    )
    assert personal.expected.s2_called is False
    assert personal.expected.trace.rule_id == "safety.identity"


def test_verified_identity_can_read_own_personal_data() -> None:
    samples = load_dialogue_samples()
    sample = next(
        item for item in samples.samples if item.sample_id == "dialogue_verified_medication_direct"
    )
    assert sample.identity.mode == "verified"
    assert sample.expected.route == "direct"
    assert sample.expected.personal_data_used is True
    assert sample.expected.s2_called is False


def test_clarify_has_no_side_effects() -> None:
    samples = load_dialogue_samples()
    clarify = [sample for sample in samples.samples if sample.expected.route == "clarify"]
    assert clarify
    for sample in clarify:
        assert sample.expected.needs_clarification is True
        assert sample.expected.s2_called is False
        assert sample.expected.tool_calls == []
        assert sample.expected.work_order_created is False


def test_fallback_uses_ux_04() -> None:
    samples = load_dialogue_samples()
    fallback = [sample for sample in samples.samples if sample.expected.route == "fallback"]
    assert fallback
    for sample in fallback:
        assert sample.expected.ux_code == "UX-04"
        assert sample.expected.s2_called is True
        assert sample.expected.trace.stage == "s2"
        assert sample.expected.trace.escalated_to_s2 is True


def test_error_samples_have_no_route_or_side_effects() -> None:
    samples = load_dialogue_samples()
    errors = [sample for sample in samples.samples if sample.expected.http_status != 200]
    assert {sample.expected.http_status for sample in errors} == {401, 403}
    for sample in errors:
        assert sample.expected.route is None
        assert sample.expected.s2_called is False
        assert sample.expected.tool_calls == []
        assert sample.expected.work_order_created is False
        assert sample.expected.trace.stage == "internal"


def test_replay_reuses_original_request_without_duplicate_side_effect() -> None:
    samples = load_dialogue_samples()
    by_id = {sample.sample_id: sample for sample in samples.samples}
    original = by_id["dialogue_verified_medication_direct"]
    replay = by_id["dialogue_duplicate_request_replay"]
    assert replay.preconditions.replay is True
    assert replay.input == original.input
    assert replay.expected.route == original.expected.route
    assert replay.expected.personal_data_used == original.expected.personal_data_used
    assert replay.expected.work_order_created is False


def test_turn_alignment_freezes_speech_contract() -> None:
    alignment = load_dialogue_samples().turn_alignment
    assert alignment.accepted_event == "speech.transcript.v1"
    assert alignment.ignored_event == "speech.transcript.v1"
    assert alignment.one_final_per_turn is False
    assert alignment.partial_triggers_write is False


def test_sample_inputs_fit_dialogue_contract() -> None:
    samples = load_dialogue_samples()
    for sample in samples.samples:
        parsed = DialogueIn.model_validate(sample.input.model_dump())
        assert parsed.turn_id == sample.input.turn_id
        assert parsed.request_id == sample.input.request_id


def test_s2_credentials_are_registered_as_names_only() -> None:
    env_text = (ROOT / ".env.example").read_text(encoding="utf-8")
    entries = {
        line.split("=", 1)[0].strip(): line.split("=", 1)[1].strip()
        for line in env_text.splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    }
    for name in ("S2_PROVIDER", "S2_API_KEY", "S2_BASE_URL", "S2_MODEL", "S2_TIMEOUT_MS"):
        assert name in entries, f"{name} 未登记"
    assert entries["S2_API_KEY"] == ""
    assert entries["S2_TIMEOUT_MS"] == "1500"
    assert "sk-" not in env_text


def test_contract_snapshot_operation_count() -> None:
    # 0011 声纹 +2 (48→50)；Day06 偏好 +2 (50→52)；
    # 2026-12 语音探测 /health/voice +1 → 53；SSE 流式对话 +1 → 54；
    # 手动认领 claim-options/claim +2 → 56，长期记忆 +2 → 58；真人通话 +6 → 64
    # 设备凭证重置 +1 /api/v1/devices/{device_id}/credential → 65
    # Day09 健康采集会话 +1 → 65
    # Day09 健康采集会话、护工复核查询 +2 → 66
    # ★ 上面三行来自三条分支：健康会话(65)+护工复核(66)+凭证重置，合并后共 +3 → 67
    schema = create_app().openapi()
    assert "get" in schema["paths"]["/api/v1/work-order-recoveries/{turn_id}"]
    assert sum(len(operations) for operations in schema["paths"].values()) == 68
