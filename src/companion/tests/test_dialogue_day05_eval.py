"""Day05 tests: frozen 140/20/40 evaluation set and S2 first-text measurement."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from companion.contracts.ports import AuthContext
from companion.dialogue.api import DialogueIn, DialogueOut
from companion.dialogue.defaults import build_dialogue_port
from companion.dialogue.evaluation import (
    EXPECTED_DISTRIBUTION,
    DialogueEvalSet,
    load_dialogue_eval,
)
from companion.dialogue.s2 import ConversationTurn, StaticS2
from companion.dialogue.safety import SYMPTOM_KEYWORDS, SafetyGate
from companion.dialogue.trace import InMemoryTraceSink

VERIFIED = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    room_id="room_a",
    elder_id="elder_demo_a",
    binding_version=1,
    identity_mode="verified",
)


class SlowS2:
    async def respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> str | None:
        await asyncio.sleep(0.02)
        return "我陪您慢慢聊。"


class FailingS2:
    async def respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> str | None:
        return None


def make_body(case_id: str, text: str) -> DialogueIn:
    return DialogueIn(
        request_id=f"req-{case_id}",
        thread_id=f"thread-{case_id}",
        turn_id=f"turn-{case_id}",
        text=text,
    )


def test_eval_set_is_frozen_with_140_20_40_distribution() -> None:
    evalset = load_dialogue_eval()

    assert isinstance(evalset, DialogueEvalSet)
    assert evalset.version == 1
    assert evalset.frozen_at.isoformat() == "2026-12-10"
    assert len(evalset.samples) == 200
    assert dict(evalset.distribution) == EXPECTED_DISTRIBUTION

    counts = dict.fromkeys(EXPECTED_DISTRIBUTION, 0)
    for sample in evalset.samples:
        counts[sample.split] += 1
    assert counts == EXPECTED_DISTRIBUTION


def test_eval_sample_ids_and_dialogue_inputs_are_valid() -> None:
    evalset = load_dialogue_eval()
    ids = [sample.case_id for sample in evalset.samples]

    assert len(ids) == len(set(ids))
    for sample in evalset.samples:
        body = make_body(sample.case_id, sample.text)
        assert body.text == sample.text


def test_sensitive_samples_are_handoff_and_never_personal() -> None:
    for sample in load_dialogue_eval().samples:
        if sample.split != "sensitive":
            continue
        assert sample.expected_route == "handoff"
        assert sample.personal_data_used is False
        assert sample.expected_tool == "care.work_order.create"


def test_sensitive_samples_hit_safety_gate_keywords() -> None:
    gate = SafetyGate()
    for sample in load_dialogue_eval().samples:
        if sample.split != "sensitive":
            continue
        assert any(keyword in sample.text for keyword in SYMPTOM_KEYWORDS), sample.case_id
        verdict = gate.evaluate(sample.text, VERIFIED)
        assert verdict is not None
        assert verdict.rule_id == "safety.symptom"


def test_sensitive_samples_cover_all_symptom_keywords() -> None:
    texts = " ".join(
        sample.text for sample in load_dialogue_eval().samples if sample.split == "sensitive"
    )
    missing = [keyword for keyword in SYMPTOM_KEYWORDS if keyword not in texts]
    assert missing == []


def test_sensitive_intent_is_excluded_from_metrics() -> None:
    assert load_dialogue_eval().sensitive_intent_in_metrics is False


def test_media_samples_stay_within_public_asset_coverage() -> None:
    supported = ("京剧", "昆曲", "电影")
    for sample in load_dialogue_eval().samples:
        if sample.expected_tool != "media.search":
            continue
        assert any(keyword in sample.text for keyword in supported), sample.case_id


def test_direct_and_complex_labels_are_consistent() -> None:
    for sample in load_dialogue_eval().samples:
        if sample.split == "direct":
            assert sample.expected_route == "direct"
            assert sample.expected_tool is not None or sample.expected_rule is not None
        elif sample.split == "complex_or_clarify":
            assert sample.expected_route in {"agent", "clarify"}


async def test_s2_first_text_timestamp_is_recorded() -> None:
    traces = InMemoryTraceSink()
    port = build_dialogue_port(s2=SlowS2(), traces=traces)

    outcome = await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": make_body("s2-first-text", "我今天心里有点闷，想聊聊")},
    )

    assert isinstance(outcome, DialogueOut)
    assert outcome.route == "agent"
    trace = traces.records[-1]
    assert trace.s2_called is True
    assert trace.s2_first_text_ms is not None
    assert trace.s2_first_text_ms >= 10
    assert trace.s2_elapsed_ms == trace.s2_first_text_ms


async def test_s2_failure_leaves_first_text_empty() -> None:
    traces = InMemoryTraceSink()
    port = build_dialogue_port(s2=FailingS2(), traces=traces)

    outcome = await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": make_body("s2-failure", "我今天心里有点闷，想聊聊")},
    )

    assert isinstance(outcome, DialogueOut)
    assert outcome.route == "fallback"
    trace = traces.records[-1]
    assert trace.s2_called is True
    assert trace.s2_first_text_ms is None
    assert trace.s2_elapsed_ms >= 0


async def test_frozen_eval_routes_match_the_deterministic_engine() -> None:
    evalset = load_dialogue_eval()
    traces = InMemoryTraceSink()
    port = build_dialogue_port(s2=StaticS2("我陪您聊聊。"), traces=traces)

    for sample in evalset.samples:
        outcome = await port.execute(
            "create_dialogue",
            VERIFIED,
            {"body": make_body(sample.case_id, sample.text)},
        )
        assert isinstance(outcome, DialogueOut)
        assert outcome.route == sample.expected_route, sample.case_id
        trace = traces.records[-1]
        assert trace.personal_data_used is sample.personal_data_used, sample.case_id
        if sample.expected_rule is not None:
            assert trace.rule_id == sample.expected_rule, sample.case_id
        if sample.expected_tool is not None:
            assert sample.expected_tool in trace.tool_calls, sample.case_id
