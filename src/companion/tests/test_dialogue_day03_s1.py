"""Day03: S1 decision, adapter, routing and trace tests."""

from __future__ import annotations

import time
from collections.abc import Sequence

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response

from companion.contracts.ports import AuthContext, DeviceLoginIn, LoginIn, LoginOut, PersonaRef
from companion.dialogue.port import DialoguePort
from companion.dialogue.rules import RuleEngine
from companion.dialogue.s1 import S1Decision, SystemOneUnavailable
from companion.dialogue.s1_adapter import SystemOneAdapter
from companion.dialogue.s2 import ConversationTurn, S2Responder
from companion.dialogue.safety import SafetyGate
from companion.dialogue.tools import (
    InMemoryMedicationReader,
    InMemoryWorkOrderTool,
    MediaChoice,
    StaticMediaCatalog,
    StaticWeatherTool,
    ToolError,
    WeatherQuery,
    WeatherReading,
    WeatherTool,
    WorkOrderTool,
)
from companion.dialogue.trace import InMemoryTraceSink
from companion.main import app as default_app
from companion.main import create_app
from companion.security.auth import IdentityType
from companion.security.guards import RuntimeContext
from companion.system_one.base import Decision, Intent

VERIFIED = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    room_id="room_a",
    elder_id="elder_demo_a",
    binding_version=1,
    identity_mode="verified",
)
GENERIC = AuthContext(
    actor_id="pad_demo_02",
    role="device",
    device_id="pad_demo_02",
    room_id="room_b",
    identity_mode="generic",
)


class FakeAuth:
    async def persona_for(self, actor: AuthContext) -> PersonaRef | None:
        return None

    async def authenticate(self, token: str) -> AuthContext | None:
        if token == "verified":
            return VERIFIED
        if token == "generic":
            return GENERIC
        return None

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        return True

    async def login(self, payload: LoginIn) -> LoginOut | None:
        return None

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        return None


class StubClassifier:
    def __init__(
        self,
        decision: Decision | None = None,
        *,
        delay: float = 0.0,
        error: Exception | None = None,
    ) -> None:
        self.decision = decision or Decision(
            intent=Intent.OTHER, confidence=0.4, needs_escalation=True
        )
        self.delay = delay
        self.error = error
        self.seen_ctx: RuntimeContext | None = None

    def classify(self, text: str, ctx: RuntimeContext | None = None) -> Decision:
        self.seen_ctx = ctx
        if self.delay:
            time.sleep(self.delay)
        if self.error is not None:
            raise self.error
        return self.decision


class AlwaysClarifyPolicy:
    def __call__(self, text: str, decision: Decision) -> bool:
        return True


class RecordingS2:
    def __init__(self, reply: str | None = "我在听，您慢慢说。") -> None:
        self.reply = reply
        self.calls: list[str] = []

    async def respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> str | None:
        self.calls.append(text)
        return self.reply


class FailingWeatherTool:
    async def read(self, query: WeatherQuery, auth_context: AuthContext) -> WeatherReading:
        raise ToolError("DEPENDENCY_UNAVAILABLE", "weather fixture down")


class RedChamberCatalog(StaticMediaCatalog):
    async def resolve(self, text: str) -> MediaChoice | None:
        if "红楼" in text:
            return MediaChoice(
                media_id="media_opera_yue",
                title="越剧《红楼梦》选段",
                media_type="opera",
            )
        return None


def decision(
    intent: Intent,
    *,
    confidence: float = 0.92,
    needs_escalation: bool = False,
    sensitive: bool = False,
) -> Decision:
    return Decision(
        intent=intent,
        confidence=confidence,
        is_sensitive=sensitive,
        needs_escalation=needs_escalation,
    )


def make_port(
    *,
    s1: SystemOneAdapter | None = None,
    classifier: StubClassifier | None = None,
    s2: S2Responder | None = None,
    weather: WeatherTool | None = None,
    media: StaticMediaCatalog | None = None,
) -> tuple[DialoguePort, InMemoryTraceSink, WorkOrderTool]:
    traces = InMemoryTraceSink()
    work_orders = InMemoryWorkOrderTool()
    rules = RuleEngine(
        weather=weather or StaticWeatherTool(),
        medications=InMemoryMedicationReader(),
        media=media or StaticMediaCatalog(),
        work_orders=work_orders,
    )
    port = DialoguePort(
        s1=s1,
        classifier=classifier,
        safety=SafetyGate(),
        rules=rules,
        s2=s2 or RecordingS2(),
        traces=traces,
        work_orders=work_orders,
    )
    return port, traces, work_orders


def make_app(port: DialoguePort) -> FastAPI:
    return create_app(authorizer=FakeAuth(), domain_ports={"dialogue": port})


async def post_dialogue(
    app: FastAPI,
    token: str,
    *,
    text: str,
    request_id: str,
    thread_id: str = "thread_day03",
    turn_id: str = "turn_day03",
) -> Response:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.post(
            "/api/v1/dialogues",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "request_id": request_id,
                "thread_id": thread_id,
                "turn_id": turn_id,
                "text": text,
                "locale": "zh-CN",
            },
        )


# M2: S1Decision


def test_s1_decision_ok_carries_fields() -> None:
    result = S1Decision.from_decision(
        decision(Intent.WEATHER), elapsed_ms=3.5, needs_clarification=True
    )
    assert result.status == "ok"
    assert result.intent is Intent.WEATHER
    assert result.confidence == 0.92
    assert result.needs_clarification is True
    assert result.elapsed_ms == 3.5


def test_s1_decision_timeout_has_no_fabricated_result() -> None:
    result = S1Decision.timeout(elapsed_ms=200.1, model_version="mock-v0")
    assert result.status == "timeout"
    assert result.intent is None
    assert result.confidence is None
    assert result.needs_escalation is True


def test_s1_decision_unavailable_has_no_intent() -> None:
    result = S1Decision.unavailable(elapsed_ms=1.0, model_version="mock-v0")
    assert result.status == "unavailable"
    assert result.intent is None
    assert result.confidence is None


def test_s1_decision_rejects_invalid_ok_result() -> None:
    with pytest.raises(ValueError):
        S1Decision(status="ok", intent=None, confidence=None)
    with pytest.raises(ValueError):
        S1Decision(status="ok", intent=Intent.CHAT, confidence=1.1)


def test_s1_decision_rejects_fabricated_failure() -> None:
    with pytest.raises(ValueError):
        S1Decision(status="timeout", intent=Intent.CHAT, confidence=0.4)
    with pytest.raises(ValueError):
        S1Decision(status="timeout", needs_escalation=False)


def test_s1_decision_trace_fields_are_flat() -> None:
    fields = S1Decision.from_decision(decision(Intent.CHAT), elapsed_ms=2.0).to_trace_fields()
    assert fields["s1_status"] == "ok"
    assert fields["s1_intent"] == "闲聊"
    assert fields["s1_confidence"] == 0.92
    assert fields["s1_elapsed_ms"] == 2.0
    assert "text" not in fields


# M3: SystemOneAdapter


async def test_adapter_returns_ok() -> None:
    adapter = SystemOneAdapter(StubClassifier(decision(Intent.WEATHER)))
    result = await adapter.classify("今儿天儿如何", VERIFIED)
    assert result.status == "ok"
    assert result.intent is Intent.WEATHER
    assert result.elapsed_ms >= 0


async def test_adapter_timeout_returns_timeout() -> None:
    adapter = SystemOneAdapter(StubClassifier(decision(Intent.WEATHER), delay=0.05), timeout_ms=10)
    result = await adapter.classify("今儿天儿如何", VERIFIED)
    assert result.status == "timeout"
    assert result.intent is None


async def test_adapter_exception_returns_unavailable() -> None:
    adapter = SystemOneAdapter(StubClassifier(error=SystemOneUnavailable("fixture")), timeout_ms=50)
    result = await adapter.classify("随便聊聊", VERIFIED)
    assert result.status == "unavailable"
    assert result.intent is None


async def test_adapter_builds_runtime_context() -> None:
    classifier = StubClassifier(decision(Intent.WEATHER))
    adapter = SystemOneAdapter(classifier)
    await adapter.classify("今儿天儿如何", GENERIC)
    assert classifier.seen_ctx is not None
    assert classifier.seen_ctx.elder_id == ""
    assert classifier.seen_ctx.identity_type is IdentityType.DEVICE
    assert classifier.seen_ctx.privacy_constrained is True


async def test_adapter_uses_injected_clarification_policy() -> None:
    adapter = SystemOneAdapter(
        StubClassifier(decision(Intent.OPERA)),
        clarification_policy=AlwaysClarifyPolicy(),
    )
    result = await adapter.classify("来一段红楼", VERIFIED)
    assert result.needs_clarification is True


async def test_adapter_default_policy_does_not_clarify() -> None:
    adapter = SystemOneAdapter(StubClassifier(decision(Intent.OPERA)))
    result = await adapter.classify("来一段红楼", VERIFIED)
    assert result.needs_clarification is False


# M4: DialoguePort routing


async def test_s1_high_confidence_weather_directs_without_s2() -> None:
    s2 = RecordingS2()
    port, traces, _ = make_port(
        s1=SystemOneAdapter(StubClassifier(decision(Intent.WEATHER))), s2=s2
    )
    response = await post_dialogue(
        make_app(port), "verified", text="今儿天儿如何", request_id="req_weather_s1"
    )
    assert response.status_code == 200
    assert response.json()["data"]["route"] == "direct"
    trace = traces.records[-1]
    assert trace.stage == "s1"
    assert trace.rule_id == "weather.read"
    assert trace.s2_called is False
    assert trace.s1_elapsed_ms >= 0
    assert s2.calls == []


async def test_s1_high_confidence_medication_directs() -> None:
    port, traces, _ = make_port(s1=SystemOneAdapter(StubClassifier(decision(Intent.MEDICATION))))
    response = await post_dialogue(
        make_app(port), "verified", text="我的处方是什么", request_id="req_med_s1"
    )
    assert response.status_code == 200
    assert response.json()["data"]["route"] == "direct"
    assert "药" in response.json()["data"]["reply_text"]
    assert traces.records[-1].personal_data_used is True


async def test_s1_high_confidence_media_directs_with_custom_catalog() -> None:
    port, traces, _ = make_port(
        s1=SystemOneAdapter(StubClassifier(decision(Intent.MOVIE))),
        media=RedChamberCatalog(),
    )
    response = await post_dialogue(
        make_app(port), "verified", text="来一段红楼", request_id="req_media_s1"
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "direct"
    assert data["client_action"]["media_id"] == "media_opera_yue"
    assert traces.records[-1].s2_called is False


async def test_s1_escalation_flag_forces_s2() -> None:
    s2 = RecordingS2("我在听。")
    port, traces, _ = make_port(
        s1=SystemOneAdapter(
            StubClassifier(decision(Intent.WEATHER, confidence=0.92, needs_escalation=True))
        ),
        s2=s2,
    )
    response = await post_dialogue(
        make_app(port), "verified", text="今儿天儿如何", request_id="req_escalate"
    )
    assert response.status_code == 200
    assert response.json()["data"]["route"] == "agent"
    assert traces.records[-1].s2_called is True
    assert s2.calls == ["今儿天儿如何"]


async def test_s1_timeout_falls_back_to_s2() -> None:
    s2 = RecordingS2("我在听。")
    port, traces, _ = make_port(
        s1=SystemOneAdapter(StubClassifier(decision(Intent.CHAT), delay=0.05), timeout_ms=10),
        s2=s2,
    )
    response = await post_dialogue(
        make_app(port), "verified", text="我想聊聊", request_id="req_timeout_day03"
    )
    assert response.status_code == 200
    trace = traces.records[-1]
    assert trace.s1_status == "timeout"
    assert trace.s2_called is True


async def test_s1_sensitive_handoff_skips_s2() -> None:
    s2 = RecordingS2()
    port, traces, work_orders = make_port(
        s1=SystemOneAdapter(StubClassifier(decision(Intent.OTHER, confidence=1.0, sensitive=True))),
        s2=s2,
    )
    response = await post_dialogue(
        make_app(port), "verified", text="我有点难受", request_id="req_s1_sensitive_day03"
    )
    assert response.status_code == 200
    assert response.json()["data"]["route"] == "handoff"
    assert traces.records[-1].work_order_created is True
    assert s2.calls == []
    assert len(work_orders.requests) == 1  # type: ignore[attr-defined]


async def test_s1_generic_medication_handoff_skips_s2() -> None:
    s2 = RecordingS2()
    port, traces, _ = make_port(
        s1=SystemOneAdapter(StubClassifier(decision(Intent.MEDICATION))), s2=s2
    )
    response = await post_dialogue(
        make_app(port), "generic", text="我的处方是什么", request_id="req_generic_med_day03"
    )
    assert response.status_code == 200
    assert response.json()["data"]["route"] == "handoff"
    assert traces.records[-1].ux_code == "UX-03"
    assert s2.calls == []


async def test_s1_needs_clarification_has_no_side_effects() -> None:
    s2 = RecordingS2()
    port, traces, work_orders = make_port(
        s1=SystemOneAdapter(
            StubClassifier(decision(Intent.OPERA)),
            clarification_policy=AlwaysClarifyPolicy(),
        ),
        s2=s2,
    )
    response = await post_dialogue(
        make_app(port), "verified", text="来一段红楼", request_id="req_s1_clarify"
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "clarify"
    assert data["needs_clarification"] is True
    trace = traces.records[-1]
    assert trace.clarify_reason == "s1.needs_clarification"
    assert trace.tool_calls == []
    assert trace.work_order_created is False
    assert s2.calls == []
    assert work_orders.requests == []  # type: ignore[attr-defined]


async def test_s1_media_no_match_clarifies() -> None:
    port, traces, _ = make_port(s1=SystemOneAdapter(StubClassifier(decision(Intent.MOVIE))))
    response = await post_dialogue(
        make_app(port), "verified", text="来一段红楼", request_id="req_media_no_match"
    )
    assert response.status_code == 200
    assert response.json()["data"]["route"] == "clarify"
    assert traces.records[-1].clarify_reason == "media.missing_genre"


async def test_s1_direct_tool_failure_falls_back() -> None:
    s2 = RecordingS2()
    port, traces, _ = make_port(
        s1=SystemOneAdapter(StubClassifier(decision(Intent.WEATHER))),
        s2=s2,
        weather=FailingWeatherTool(),
    )
    response = await post_dialogue(
        make_app(port), "verified", text="今儿天儿如何", request_id="req_direct_fail"
    )
    assert response.status_code == 200
    assert response.json()["data"]["route"] == "fallback"
    assert traces.records[-1].ux_code == "UX-04"
    assert s2.calls == []


async def test_s1_chat_intent_goes_s2() -> None:
    s2 = RecordingS2("我在听。")
    port, traces, _ = make_port(s1=SystemOneAdapter(StubClassifier(decision(Intent.CHAT))), s2=s2)
    response = await post_dialogue(
        make_app(port), "verified", text="随便聊聊", request_id="req_chat_s2"
    )
    assert response.status_code == 200
    assert response.json()["data"]["route"] == "agent"
    assert traces.records[-1].s2_called is True


# M5: Trace


async def test_trace_records_clarify_reason_and_s1_fields() -> None:
    port, traces, _ = make_port(
        s1=SystemOneAdapter(
            StubClassifier(decision(Intent.OPERA)),
            clarification_policy=AlwaysClarifyPolicy(),
        )
    )
    await post_dialogue(
        make_app(port), "verified", text="来一段红楼", request_id="req_trace_fields"
    )
    trace = traces.records[-1]
    assert trace.s1_status == "ok"
    assert trace.s1_intent == "听戏"
    assert trace.s1_confidence == 0.92
    assert trace.s1_elapsed_ms >= 0
    assert trace.s1_needs_clarification is True
    assert trace.clarify_reason == "s1.needs_clarification"


async def test_trace_does_not_store_raw_text() -> None:
    port, traces, _ = make_port(
        s1=SystemOneAdapter(StubClassifier(decision(Intent.CHAT))),
        s2=RecordingS2(None),
    )
    await post_dialogue(
        make_app(port), "verified", text="这是一段私密内容", request_id="req_trace_privacy"
    )
    dumped = str(traces.records[-1].model_dump())
    assert "这是一段私密内容" not in dumped


# M6: entry and E05


def test_default_app_uses_real_dialogue_port() -> None:
    assert isinstance(default_app.state.domain_ports["dialogue"], DialoguePort)


async def test_http_trace_id_matches_response_header() -> None:
    port, traces, _ = make_port(s1=SystemOneAdapter(StubClassifier(decision(Intent.CHAT))))
    response = await post_dialogue(
        make_app(port), "verified", text="随便聊聊", request_id="req_trace_header"
    )
    assert response.status_code == 200
    assert response.headers["X-Trace-Id"] == traces.records[-1].trace_id


async def test_e05_rules_direct_when_s1_unavailable() -> None:
    s2 = RecordingS2()
    port, traces, _ = make_port(
        s1=SystemOneAdapter(StubClassifier(error=SystemOneUnavailable("off")), timeout_ms=50),
        s2=s2,
    )
    response = await post_dialogue(
        make_app(port), "verified", text="今天天气怎么样", request_id="req_e05_rule"
    )
    assert response.status_code == 200
    assert response.json()["data"]["route"] == "direct"
    assert traces.records[-1].s2_called is False
    assert s2.calls == []


async def test_e05_sensitive_stays_out_of_s2() -> None:
    s2 = RecordingS2()
    port, traces, _ = make_port(
        s1=SystemOneAdapter(StubClassifier(error=SystemOneUnavailable("off")), timeout_ms=50),
        s2=s2,
    )
    response = await post_dialogue(
        make_app(port), "verified", text="我胸痛，喘不上气", request_id="req_e05_sensitive"
    )
    assert response.status_code == 200
    assert response.json()["data"]["route"] == "handoff"
    assert traces.records[-1].s2_called is False
    assert s2.calls == []


async def test_e05_double_failure_returns_ux04() -> None:
    port, traces, _ = make_port(
        s1=SystemOneAdapter(StubClassifier(error=SystemOneUnavailable("off")), timeout_ms=50),
        s2=RecordingS2(None),
    )
    response = await post_dialogue(
        make_app(port), "verified", text="我想聊聊", request_id="req_e05_double"
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "fallback"
    assert "暂时" in data["reply_text"]
    assert traces.records[-1].ux_code == "UX-04"
