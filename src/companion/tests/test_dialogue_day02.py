"""Day02 routing, safety, tool contract, and failure-path tests."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from pydantic import ValidationError

from companion.config import Settings
from companion.contracts.ports import (
    AuthContext,
    DeviceLoginIn,
    LoginIn,
    LoginOut,
    PersonaRef,
)
from companion.dialogue.defaults import build_dialogue_port
from companion.dialogue.port import DialoguePort, ThreadRegistry
from companion.dialogue.rules import RuleEngine
from companion.dialogue.s1 import SystemOneTimeout, SystemOneUnavailable
from companion.dialogue.s2 import S2Responder, StaticS2, UnavailableS2
from companion.dialogue.safety import SafetyGate
from companion.dialogue.tools import (
    FailingWorkOrderTool,
    FamilyReportRequest,
    InMemoryFamilyReportTool,
    InMemoryMedicationReader,
    InMemoryWorkOrderTool,
    StaticMediaCatalog,
    StaticWeatherTool,
    ToolError,
    WeatherQuery,
    WeatherReading,
    WeatherTool,
    WorkOrderRequest,
    WorkOrderTool,
)
from companion.dialogue.trace import InMemoryTraceSink, TraceSink
from companion.main import create_app
from companion.security.guards import RuntimeContext
from companion.system_one.base import Decision, Intent, SystemOneClassifier
from companion.system_one.mock import MockClassifier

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


class TimeoutClassifier:
    def classify(self, text: str, ctx: RuntimeContext | None = None) -> Decision:
        raise SystemOneTimeout("fixture timeout")


class UnavailableClassifier:
    def classify(self, text: str, ctx: RuntimeContext | None = None) -> Decision:
        raise SystemOneUnavailable("fixture unavailable")


class SensitiveClassifier:
    def classify(self, text: str, ctx: RuntimeContext | None = None) -> Decision:
        return Decision(
            intent=Intent.OTHER,
            confidence=1.0,
            is_sensitive=True,
            needs_escalation=False,
            model_version="fixture-sensitive",
        )


class FailingWeatherTool:
    async def read(self, query: WeatherQuery, auth_context: AuthContext) -> WeatherReading:
        raise ToolError("DEPENDENCY_UNAVAILABLE", "weather fixture down")


def make_port(
    *,
    classifier: SystemOneClassifier | None = None,
    s2: S2Responder | None = None,
    traces: TraceSink | None = None,
    work_orders: WorkOrderTool | None = None,
    weather: WeatherTool | None = None,
    threads: ThreadRegistry | None = None,
) -> tuple[DialoguePort, InMemoryTraceSink, WorkOrderTool]:
    actual_traces = traces if isinstance(traces, InMemoryTraceSink) else InMemoryTraceSink()
    actual_work_orders = work_orders or InMemoryWorkOrderTool()
    rules = RuleEngine(
        weather=weather or StaticWeatherTool(),
        medications=InMemoryMedicationReader(),
        media=StaticMediaCatalog(),
        work_orders=actual_work_orders,
    )
    port = DialoguePort(
        classifier=classifier or MockClassifier(),
        safety=SafetyGate(),
        rules=rules,
        s2=s2 or StaticS2(),
        traces=actual_traces,
        work_orders=actual_work_orders,
        threads=threads,
    )
    return port, actual_traces, actual_work_orders


def make_app(
    *,
    classifier: SystemOneClassifier | None = None,
    s2: S2Responder | None = None,
    work_orders: WorkOrderTool | None = None,
    weather: WeatherTool | None = None,
    threads: ThreadRegistry | None = None,
) -> tuple[FastAPI, InMemoryTraceSink, WorkOrderTool]:
    port, traces, actual_work_orders = make_port(
        classifier=classifier,
        s2=s2,
        work_orders=work_orders,
        weather=weather,
        threads=threads,
    )
    app = create_app(authorizer=FakeAuth(), domain_ports={"dialogue": port})
    return app, traces, actual_work_orders


async def post_dialogue(
    app: FastAPI,
    token: str,
    *,
    text: str,
    request_id: str = "req_day02",
    thread_id: str = "thread_day02",
    turn_id: str = "turn_day02",
) -> Response:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        return await client.post(
            "/api/v1/dialogues",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "request_id": request_id,
                "thread_id": thread_id,
                "turn_id": turn_id,
                "text": text,
            },
        )


async def test_weather_direct_for_verified_and_generic() -> None:
    app, traces, _ = make_app()
    for token, thread in (("verified", "thread_weather_a"), ("generic", "thread_weather_g")):
        response = await post_dialogue(
            app, token, text="今天天气怎么样", request_id=f"req_{token}", thread_id=thread
        )
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["route"] == "direct"
        assert "天气" in data["reply_text"]
        assert data["needs_clarification"] is False
    weather_traces = [trace for trace in traces.records if trace.rule_id == "weather.read"]
    assert len(weather_traces) == 2
    assert all(trace.s2_called is False for trace in weather_traces)
    assert all(trace.tool_calls == ["weather.read"] for trace in weather_traces)


async def test_ambiguous_media_clarifies_without_side_effects() -> None:
    app, traces, work_orders = make_app()
    response = await post_dialogue(app, "verified", text="放一个", request_id="req_media")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "clarify"
    assert data["needs_clarification"] is True
    assert "剧种" in data["reply_text"]
    trace = traces.records[-1]
    assert trace.stage == "clarify"
    assert trace.tool_calls == []
    assert trace.work_order_created is False
    assert trace.s2_called is False
    assert work_orders.requests == []  # type: ignore[attr-defined]


async def test_explicit_media_plays_with_server_media_id() -> None:
    app, traces, _ = make_app()
    response = await post_dialogue(app, "verified", text="我想听京剧", request_id="req_jingju")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "direct"
    assert data["client_action"] == {
        "type": "play",
        "media_id": "media_opera_beijing_01",
        "volume": None,
    }
    trace = traces.records[-1]
    assert trace.rule_id == "media.play"
    assert trace.s2_called is False


async def test_missing_media_genre_clarifies_with_available_assets() -> None:
    """越剧没有素材：诚实告知并推荐现有剧目，不能伪造 media_id。"""
    app, traces, _ = make_app()
    response = await post_dialogue(app, "verified", text="我想听越剧", request_id="req_yue")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "clarify"
    assert data["needs_clarification"] is True
    assert data["client_action"] is None
    assert "没有越剧" in data["reply_text"]
    assert "京剧" in data["reply_text"]
    assert traces.records[-1].rule_id == "media.clarify"


async def test_media_control_actions_are_forwarded_to_pad() -> None:
    """暂停/继续/换一个/音量：pad 播放器已支持，对话域必须下发对应 action。"""
    cases = (
        ("暂停", {"type": "pause", "media_id": None, "volume": None}),
        ("继续播放", {"type": "resume", "media_id": None, "volume": None}),
        ("换一个", {"type": "next", "media_id": None, "volume": None}),
        ("声音大一点", {"type": "set_volume", "media_id": None, "volume": 1.0}),
        ("声音小一点", {"type": "set_volume", "media_id": None, "volume": 0.5}),
    )
    for index, (text, expected) in enumerate(cases):
        app, traces, _ = make_app()
        response = await post_dialogue(app, "verified", text=text, request_id=f"req_ctrl_{index}")
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["route"] == "direct"
        assert data["client_action"] == expected
        assert traces.records[-1].s2_called is False


async def test_sensitive_symptom_handoff_creates_one_work_order() -> None:
    app, traces, work_orders = make_app()
    response = await post_dialogue(
        app,
        "verified",
        text="我胸痛，喘不上气",
        request_id="req_sensitive",
        turn_id="turn_sensitive_1",
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "handoff"
    assert "工作人员" in data["reply_text"]
    trace = traces.records[-1]
    assert trace.stage == "safety"
    assert trace.rule_id == "safety.symptom"
    assert trace.s2_called is False
    assert trace.work_order_created is True
    assert trace.work_order_id == "wo_1"
    assert len(work_orders.requests) == 1  # type: ignore[attr-defined]
    assert work_orders.requests[0][1].kind == "sensitive_event"  # type: ignore[attr-defined]
    # E10-D：敏感工单必须用本次定稿 turn_id 作业务事件号，健康链路才能对齐同一事件。
    assert work_orders.requests[0][1].source_event_id == "turn_sensitive_1"  # type: ignore[attr-defined]


async def test_generic_personal_request_is_handoff() -> None:
    app, traces, work_orders = make_app()
    response = await post_dialogue(
        app, "generic", text="我早上吃什么药", request_id="req_generic_med"
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "handoff"
    assert "身份" in data["reply_text"]
    trace = traces.records[-1]
    assert trace.stage == "safety"
    assert trace.rule_id == "safety.identity"
    assert trace.s2_called is False
    assert trace.personal_data_used is False
    assert work_orders.requests == []  # type: ignore[attr-defined]


async def test_verified_medication_reads_own_plan() -> None:
    app, traces, _ = make_app()
    response = await post_dialogue(app, "verified", text="我早上吃什么药", request_id="req_med_a")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "direct"
    assert "药" in data["reply_text"]
    trace = traces.records[-1]
    assert trace.rule_id == "medication.self"
    assert trace.personal_data_used is True
    assert trace.s2_called is False


async def test_help_request_creates_help_order() -> None:
    app, traces, work_orders = make_app()
    response = await post_dialogue(
        app, "verified", text="快来帮我", request_id="req_help", turn_id="turn_help_1"
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "handoff"
    assert "工作人员" in data["reply_text"]
    trace = traces.records[-1]
    assert trace.rule_id == "care.work_order.create"
    assert trace.work_order_created is True
    assert trace.work_order_id == "wo_1"
    assert trace.s2_called is False
    assert work_orders.requests[0][1].kind == "help_request"  # type: ignore[attr-defined]
    assert work_orders.requests[0][1].source_event_id == "turn_help_1"  # type: ignore[attr-defined]


async def test_same_turn_replays_create_one_order_across_request_ids() -> None:
    """E10-D：同一语音定稿换 request_id 重试，source_event_id 不变，只建一单。"""
    app, traces, work_orders = make_app()
    first = await post_dialogue(
        app, "verified", text="快来帮我", request_id="req_turn_a", turn_id="turn_shared"
    )
    second = await post_dialogue(
        app, "verified", text="快来帮我", request_id="req_turn_b", turn_id="turn_shared"
    )
    assert first.status_code == second.status_code == 200
    assert first.json()["data"]["route"] == second.json()["data"]["route"] == "handoff"
    assert len(work_orders.requests) == 1  # type: ignore[attr-defined]
    assert work_orders.requests[0][1].source_event_id == "turn_shared"  # type: ignore[attr-defined]
    assert [trace.turn_id for trace in traces.records] == ["turn_shared", "turn_shared"]
    assert [trace.work_order_id for trace in traces.records] == ["wo_1", "wo_1"]


async def test_compound_event_same_turn_keeps_first_order() -> None:
    """E10-D：同一事件先后命中求助与敏感，按 source_event_id 复用首单，不因 kind 不同重建。"""
    app, traces, work_orders = make_app()
    await post_dialogue(
        app, "verified", text="快来帮我", request_id="req_compound_help", turn_id="turn_compound"
    )
    await post_dialogue(
        app,
        "verified",
        text="我胸痛，喘不上气",
        request_id="req_compound_sensitive",
        turn_id="turn_compound",
    )
    assert len(work_orders.requests) == 1  # type: ignore[attr-defined]
    assert work_orders.requests[0][1].kind == "help_request"  # type: ignore[attr-defined]
    assert work_orders.requests[0][1].source_event_id == "turn_compound"  # type: ignore[attr-defined]
    assert len(traces.records) == 2
    assert [trace.work_order_id for trace in traces.records] == ["wo_1", "wo_1"]


async def test_distinct_turns_create_distinct_orders() -> None:
    """去重只认 turn_id，不按长者或文本合并：新的定稿事件要建新单。"""
    app, _traces, work_orders = make_app()
    for index, turn_id in enumerate(("turn_help_a", "turn_help_b"), start=1):
        response = await post_dialogue(
            app, "verified", text="快来帮我", request_id=f"req_turn_{index}", turn_id=turn_id
        )
        assert response.status_code == 200
    assert [request.source_event_id for _, request in work_orders.requests] == [  # type: ignore[attr-defined]
        "turn_help_a",
        "turn_help_b",
    ]


async def test_s1_timeout_falls_back_to_s2() -> None:
    app, traces, _ = make_app(classifier=TimeoutClassifier(), s2=StaticS2("我在听，您慢慢说。"))
    response = await post_dialogue(
        app, "verified", text="我今天心里有点闷，想聊聊", request_id="req_timeout"
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "agent"
    assert "听" in data["reply_text"]
    trace = traces.records[-1]
    assert trace.s1_status == "timeout"
    assert trace.escalated_to_s2 is True
    assert trace.s2_called is True


async def test_s1_unavailable_falls_back_to_s2() -> None:
    app, traces, _ = make_app(classifier=UnavailableClassifier(), s2=StaticS2("我在听，您慢慢说。"))
    response = await post_dialogue(
        app, "verified", text="我想说说以前的事", request_id="req_unavailable"
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "agent"
    trace = traces.records[-1]
    assert trace.s1_status == "unavailable"
    assert trace.s2_called is True


async def test_generic_s1_health_intent_is_handoff() -> None:
    app, traces, _ = make_app()
    response = await post_dialogue(app, "generic", text="我不舒服", request_id="req_generic_health")
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "handoff"
    assert "身份" in data["reply_text"]
    trace = traces.records[-1]
    assert trace.stage == "safety"
    assert trace.rule_id == "safety.identity"
    assert trace.s2_called is False


async def test_s1_sensitive_signal_creates_work_order_without_s2() -> None:
    app, traces, work_orders = make_app(classifier=SensitiveClassifier())
    response = await post_dialogue(
        app,
        "verified",
        text="我有点难受",
        request_id="req_s1_sensitive",
        turn_id="turn_s1_1",
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "handoff"
    assert "工作人员" in data["reply_text"]
    trace = traces.records[-1]
    assert trace.stage == "safety"
    assert trace.rule_id == "safety.s1_sensitive"
    assert trace.s2_called is False
    assert trace.work_order_created is True
    assert work_orders.requests[0][1].kind == "sensitive_event"  # type: ignore[attr-defined]
    assert work_orders.requests[0][1].source_event_id == "turn_s1_1"  # type: ignore[attr-defined]
    assert trace.work_order_id == "wo_1"


async def test_s2_failure_returns_ux04() -> None:
    app, traces, _ = make_app(s2=UnavailableS2())
    response = await post_dialogue(
        app, "verified", text="帮我安排一下明天的活动", request_id="req_s2_fail"
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "fallback"
    assert "暂时" in data["reply_text"]
    trace = traces.records[-1]
    assert trace.ux_code == "UX-04"
    assert trace.s2_called is True


async def test_duplicate_request_replays_without_new_side_effect() -> None:
    app, traces, work_orders = make_app()
    first = await post_dialogue(app, "verified", text="我胸痛，喘不上气", request_id="req_replay")
    second = await post_dialogue(app, "verified", text="我胸痛，喘不上气", request_id="req_replay")
    assert first.status_code == second.status_code == 200
    assert first.json()["data"] == second.json()["data"]
    assert len(work_orders.requests) == 1  # type: ignore[attr-defined]
    assert len(traces.records) == 1

    conflict = await post_dialogue(app, "verified", text="今天天气怎么样", request_id="req_replay")
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


async def test_foreign_thread_is_forbidden() -> None:
    threads = ThreadRegistry()
    threads.claim("thread_foreign", "elder_other")
    app, traces, work_orders = make_app(threads=threads)
    response = await post_dialogue(
        app,
        "verified",
        text="今天天气怎么样",
        request_id="req_foreign",
        thread_id="thread_foreign",
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"
    assert traces.records == []
    assert work_orders.requests == []  # type: ignore[attr-defined]


async def test_work_order_failure_returns_ux08_without_false_success() -> None:
    app, traces, _ = make_app(work_orders=FailingWorkOrderTool())
    response = await post_dialogue(
        app, "verified", text="我胸痛，喘不上气", request_id="req_order_fail"
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "handoff"
    assert "暂时" in data["reply_text"]
    assert "已提交" not in data["reply_text"]
    trace = traces.records[-1]
    assert trace.ux_code == "UX-08"
    assert trace.work_order_created is False


async def test_weather_failure_returns_ux04() -> None:
    app, traces, _ = make_app(weather=FailingWeatherTool())
    response = await post_dialogue(
        app, "verified", text="今天天气怎么样", request_id="req_weather_fail"
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "fallback"
    assert "暂时" in data["reply_text"]
    trace = traces.records[-1]
    assert trace.stage == "rule"
    assert trace.ux_code == "UX-04"
    assert trace.s2_called is False


def test_mcp_contracts_are_closed_and_required_fields_enforced() -> None:
    with pytest.raises(ValidationError):
        WeatherQuery.model_validate({"location": "社区", "elder_id": "elder_demo_a"})
    with pytest.raises(ValidationError):
        WorkOrderRequest.model_validate({"kind": "help_request", "detail": "帮我"})
    with pytest.raises(ValidationError):
        FamilyReportRequest.model_validate(
            {
                "elder_id": "elder_demo_a",
                "business_date": "2026-12-08",
                "report_version": 0,
            }
        )
    for model in (WeatherQuery, WorkOrderRequest, FamilyReportRequest):
        assert model.model_json_schema()["additionalProperties"] is False


async def test_family_report_tool_rejects_generic_identity() -> None:
    tool = InMemoryFamilyReportTool()
    request = FamilyReportRequest(
        elder_id="elder_demo_a", business_date="2026-12-08", report_version=1
    )
    with pytest.raises(ToolError) as failure:
        await tool.notify(request, GENERIC)
    assert failure.value.code == "FORBIDDEN"
    assert tool.requests == []


async def test_work_order_tool_rejects_family_role() -> None:
    tool = InMemoryWorkOrderTool()
    family = AuthContext(actor_id="family_demo_a", role="family", identity_mode="generic")
    request = WorkOrderRequest(kind="help_request", source_event_id="turn_1", detail="求助")
    with pytest.raises(ToolError) as failure:
        await tool.create(request, family)
    assert failure.value.code == "FORBIDDEN"
    assert tool.requests == []


def test_default_factory_builds_a_fail_closed_port() -> None:
    port = build_dialogue_port(settings=Settings(s2_provider=""))
    assert isinstance(port, DialoguePort)
    assert isinstance(port._s2, UnavailableS2)


# ---------- STANDBY / 关闭指令 ----------


@pytest.mark.parametrize(
    "utterance",
    [
        "关闭",
        "退出",
        "别说话了",
        "休息吧",
        "安静点",
        "停止",
        "先不说了",
    ],
)
async def test_standby_keywords_return_direct_with_standby_action(utterance: str) -> None:
    """关闭/待机类关键词由 RuleEngine 规则层拦截，不走 S1/S2。"""
    app, traces, _ = make_app()
    response = await post_dialogue(
        app, "verified", text=utterance, request_id="req_standby", thread_id="thread_sb"
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["route"] == "direct"
    assert data["client_action"] == {"type": "standby", "media_id": None, "volume": None}
    assert "休息" in data["reply_text"] or "待机" in data["reply_text"]
    trace = traces.records[-1]
    assert trace.rule_id == "session.standby"
    assert trace.s2_called is False
    assert trace.tool_calls == []


async def test_standby_mock_classifier_intent_and_threshold() -> None:
    """MockClassifier 也能识别 STANDBY 意图，置信度应高于阈值。"""
    cls = MockClassifier(confidence_threshold=0.85)
    decision = cls.classify("别说了")
    assert decision.intent is Intent.STANDBY
    assert decision.confidence >= 0.85
    assert decision.needs_escalation is False
    assert decision.is_sensitive is False
