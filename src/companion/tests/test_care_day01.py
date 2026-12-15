"""Run the Care Day01 confirmation example through the product entry point."""

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import TypeAdapter

from companion.care.api import (
    ChangeIn,
    ChangeReview,
    ConfirmIn,
    HealthIn,
    HealthReview,
    Order,
    OrderIn,
    Reminder,
)
from companion.contracts.events import CallDelivery, CallRequested
from companion.contracts.models import Instant
from companion.contracts.ports import AuthContext, DeviceLoginIn, LoginIn, LoginOut, PersonaRef
from companion.main import create_app
from companion.platform.http import ContractError

FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures"


def load_example(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeCareAuthorizer:
    def __init__(self) -> None:
        self.can_access = True

    async def persona_for(self, actor: AuthContext) -> PersonaRef | None:
        return None

    async def authenticate(self, token: str) -> AuthContext | None:
        if token == "family-fixture":
            return AuthContext(actor_id="family_demo_a", role="family", identity_mode="generic")
        if token != "care-device-fixture":
            return None
        return AuthContext(
            actor_id="pad_demo_01",
            role="device",
            device_id="pad_demo_01",
            elder_id="elder_demo_a",
            identity_mode="verified",
        )

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        return self.can_access and actor.elder_id == arguments.get("elder_id")

    async def login(self, payload: LoginIn) -> LoginOut | None:
        return None

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        return None


class FakeCare:
    def __init__(self, confirmation: Reminder) -> None:
        self.confirmation = confirmation
        self.receipts: dict[str, ConfirmIn] = {}
        self.calls = 0

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        self.calls += 1
        assert operation == "confirm_reminder"
        assert actor.elder_id == arguments["elder_id"] == self.confirmation.elder_id
        assert arguments["plan_id"] == self.confirmation.plan_id
        body = arguments["body"]
        key = arguments["idempotency_key"]
        assert isinstance(body, ConfirmIn)
        assert body.reminder_id == self.confirmation.reminder_id
        assert body.thread_id == "thread_demo_01"
        assert isinstance(key, str)
        original = self.receipts.get(key)
        if original is not None and original != body:
            raise ContractError(409, "IDEMPOTENCY_CONFLICT", "同一去重编号对应的操作内容不一致。")
        assert body.result == "confirmed"
        self.receipts.setdefault(key, body)
        return self.confirmation


async def test_care_confirm_replay_and_conflict() -> None:
    case = load_example("http.examples.json")["care_confirm_replay"]
    fake = FakeCare(Reminder.model_validate(case["response"]["data"]))
    authorizer = FakeCareAuthorizer()
    app = create_app(authorizer=authorizer, domain_ports={"care": fake})
    headers = {"Authorization": "Bearer care-device-fixture", **case["headers"]}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        for _ in range(2):
            response = await client.post(case["path"], headers=headers, json=case["request"])
            assert response.status_code == 200
            assert response.json() == {
                **case["response"],
                "trace_id": response.headers["X-Trace-Id"],
            }
        conflict = await client.post(case["path"], headers=headers, json=case["conflict_request"])
        assert conflict.status_code == case["conflict_status"]
        assert conflict.json() == {**case["conflict"], "trace_id": conflict.headers["X-Trace-Id"]}

        wrong_role = await client.post(
            case["path"],
            headers={**headers, "Authorization": "Bearer family-fixture"},
            json=case["request"],
        )
        assert wrong_role.status_code == 403
        wrong_elder = await client.post(
            case["path"].replace("elder_demo_a", "elder_demo_b"),
            headers=headers,
            json=case["request"],
        )
        assert wrong_elder.status_code == 403
        authorizer.can_access = False
        revoked = await client.post(case["path"], headers=headers, json=case["request"])
        assert revoked.status_code == 403
        assert revoked.json()["data"] is None

    assert fake.calls == 3
    assert fake.receipts == {case["headers"]["Idempotency-Key"]: ConfirmIn(**case["request"])}


def test_offline_example_correlates_call_and_preserves_deadline() -> None:
    case = load_example("care.day01.json")["reminder_outcomes"]["offline"]
    call = CallRequested.model_validate(load_example("call.requested.v1.json"))
    delivery = CallDelivery.model_validate(case["delivery_event"])
    times = TypeAdapter(Instant)
    assert delivery.payload.call_id == call.payload.call_id
    assert delivery.payload.status == "offline"
    assert case["state"] == "waiting" and case["last_outcome"] is None
    assert times.validate_python(case["next_attempt_at"]) == call.occurred_at + timedelta(minutes=5)
    assert times.validate_python(case["escalate_at"]) == call.occurred_at + timedelta(minutes=15)


@pytest.mark.parametrize("name", ["yellow", "red", "undetermined"])
def test_health_examples_use_self_report_inputs(name: str) -> None:
    case = load_example("care.day01.json")["health"][name]
    report = HealthIn.model_validate(case["request"])
    # ★ thread_id（会话号）与 source_event_id（来源事件号）都是标识字段、非健康体征，
    #   不参与 missing_fields（E10-D 加 source_event_id 后同口径排除）
    _not_vital = {"thread_id", "source_event_id"}
    missing = set(report.model_dump(exclude=_not_vital, exclude_none=False)) - set(
        report.model_dump(exclude=_not_vital, exclude_none=True)
    )
    assert missing == set(case["expected"]["missing_fields"])
    if name == "red":
        review = HealthReview.model_validate(case["doctor_review"])
        assert review.thread_id == report.thread_id


def test_help_and_plan_change_examples_use_care_request_models() -> None:
    cases = load_example("care.day01.json")
    help_request = OrderIn.model_validate(cases["help_only"]["request"])
    order = Order.model_validate(cases["help_only"]["expected"])
    assert order.model_dump(include=set(OrderIn.model_fields)) == help_request.model_dump()
    assert order.elder_id is None
    change = ChangeIn.model_validate(cases["plan_change"]["request"])
    review = ChangeReview.model_validate(cases["plan_change"]["review"])
    assert review.decision == "approve"
    assert (
        change.changes.schedule_times == cases["plan_change"]["expected_approved"]["schedule_times"]
    )


def test_daily_fact_examples_only_expose_summary_fields() -> None:
    examples = load_example("care.day01.json")
    ready = examples["daily_facts"]
    empty = examples["daily_facts_empty"]
    assert ready["query"] == {"elder_id": "elder_demo_a", "business_date": "2026-12-07"}
    assert empty == {
        "query": {"elder_id": "elder_demo_a", "business_date": "2026-12-01"},
        "expected": [],
    }
    facts = ready["expected"]
    assert [fact["kind"] for fact in facts] == ["medication", "health", "follow_up"]
    for fact in facts:
        assert set(fact) == {"source_id", "kind", "occurred_at", "summary_fragment"}
        TypeAdapter(Instant).validate_python(fact["occurred_at"])
