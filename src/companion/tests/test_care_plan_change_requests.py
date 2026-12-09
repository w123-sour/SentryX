"""E25: submitting a plan change preserves the active plan."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient, Response

from companion.care.api import Change, ChangeIn, Plan
from companion.care.plan_changes import PlanChangeRequestPort
from companion.contracts.ports import AuthContext
from companion.main import create_app
from companion.tests.test_care_approval import (
    NOW,
    PLAN_CHANGES,
    STAFF,
    ApprovalExample,
    FakeApprovalAuthorizer,
    headers,
)
from companion.tests.test_care_approval import (
    approval as approval,
)


@dataclass
class FakeRequestTransaction:
    plans: dict[str, Plan]
    receipt: Change | None
    fail_at: str | None
    inserted: Change | None = None

    async def get_plan(self, plan_id: str) -> Plan | None:
        return self.plans.get(plan_id)

    async def get_receipt(self) -> Change | None:
        if self.fail_at == "receipt_read":
            raise RuntimeError("replayed before authorization")
        return self.receipt

    async def insert_request(self, change: Change) -> None:
        self.inserted = Change.model_validate(change.model_dump(exclude_unset=True))

    async def save_receipt(self, change: Change) -> None:
        if self.fail_at == "receipt_write":
            raise RuntimeError("write failed")
        self.receipt = change.model_copy(deep=True)


class FakeRequestRepository:
    def __init__(self, plan: Plan) -> None:
        self.plans = {plan.plan_id: plan}
        self.requests: dict[str, Change] = {}
        self.receipts: dict[tuple[str, str], Change] = {}
        self.lock = asyncio.Lock()
        self.fail_at: str | None = None

    @asynccontextmanager
    async def request_transaction(
        self, actor_id: str, key: str
    ) -> AsyncIterator[FakeRequestTransaction]:
        async with self.lock:
            tx = FakeRequestTransaction(
                self.plans, self.receipts.get((actor_id, key)), self.fail_at
            )
            yield tx
            if tx.inserted is not None:
                self.requests[tx.inserted.change_id] = tx.inserted
            if tx.receipt is not None:
                self.receipts[(actor_id, key)] = tx.receipt


class RequestAuthorizer(FakeApprovalAuthorizer):
    def __init__(self, request: ChangeIn) -> None:
        super().__init__(request)
        self.scope = {STAFF: {request.elder_id}}

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        return operation == "request_plan_change"

    async def authorize_elder(self, actor: AuthContext, elder_id: str) -> bool:
        elders = self.scope.get(actor.actor_id)
        return elders is not None and elder_id in elders


@dataclass
class RequestScenario:
    client: AsyncClient
    repository: FakeRequestRepository
    authorizer: RequestAuthorizer
    request: ChangeIn
    initial_plan: Plan

    async def submit(self, key: str, *, actor: str = STAFF, **overrides: object) -> Response:
        payload = self.request.model_dump(mode="json", exclude_unset=True)
        payload.update(overrides)
        return await self.client.post(PLAN_CHANGES, headers=headers(actor, key), json=payload)

    def assert_plan_unchanged(self) -> None:
        assert self.repository.plans[self.initial_plan.plan_id] == self.initial_plan


@pytest.fixture
async def scenario(approval: ApprovalExample) -> AsyncIterator[RequestScenario]:
    request = approval.request
    plan = Plan(
        plan_id=request.plan_id,
        elder_id=request.elder_id,
        version=request.base_plan_version,
        medication_label="教学用药",
        schedule_times=["08:00"],
        starts_on=NOW.date(),
        ends_on=NOW.date() + timedelta(days=7),
    )
    repository = FakeRequestRepository(plan)
    authorizer = RequestAuthorizer(request)
    port = PlanChangeRequestPort(repository, authorizer.authorize_elder, lambda: NOW)
    app = create_app(authorizer=authorizer, domain_ports={"care": port})
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="https://test"
    ) as client:
        yield RequestScenario(client, repository, authorizer, request, plan.model_copy(deep=True))


async def test_e25_staff_request_is_pending_without_changing_plan(
    scenario: RequestScenario,
) -> None:
    result = await scenario.submit("request-01")
    assert result.status_code == 200
    response = result.json()["data"]
    assert response["status"] == "pending"
    assert response["requested_by"] == STAFF
    assert response["reviewed_by"] is None
    assert response["base_plan_version"] == 1
    saved = scenario.repository.requests[response["change_id"]]
    assert saved.changes.model_dump(exclude_unset=True) == {"schedule_times": ["09:00"]}
    assert saved.reason == scenario.request.reason
    scenario.assert_plan_unchanged()


async def test_concurrent_replay_returns_one_request_and_changed_reason_conflicts(
    scenario: RequestScenario,
) -> None:
    first, repeated = await asyncio.gather(
        scenario.submit("request-01"), scenario.submit("request-01")
    )
    conflict = await scenario.submit("request-01", reason="另一项教学调整")
    assert first.status_code == repeated.status_code == 200
    assert first.json()["data"] == repeated.json()["data"]
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert len(scenario.repository.requests) == len(scenario.repository.receipts) == 1
    scenario.assert_plan_unchanged()


async def test_explicit_end_date_clear_is_preserved_and_conflicts_with_omission(
    scenario: RequestScenario,
) -> None:
    changes = {"schedule_times": ["09:00"], "ends_on": None}
    submitted = await scenario.submit("clear-01", changes=changes)
    omission = await scenario.submit("clear-01")
    assert submitted.status_code == 200
    saved = next(iter(scenario.repository.requests.values()))
    assert saved.changes.model_dump(exclude_unset=True) == changes
    assert omission.status_code == 409
    assert omission.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    scenario.assert_plan_unchanged()


@pytest.mark.parametrize(
    ("actor", "overrides"),
    [
        ("staff_demo_b", {}),
        (STAFF, {"elder_id": "elder_demo_b"}),
        (STAFF, {"plan_id": "plan_missing"}),
        ("operator_demo_a", {}),
    ],
)
async def test_out_of_scope_request_creates_no_records(
    scenario: RequestScenario, actor: str, overrides: dict[str, str]
) -> None:
    response = await scenario.submit("denied-01", actor=actor, **overrides)
    assert response.status_code == 403
    assert response.json()["data"] is None
    assert not scenario.repository.requests
    assert not scenario.repository.receipts
    scenario.assert_plan_unchanged()


async def test_revoked_authorization_prevents_reading_old_receipt(
    scenario: RequestScenario,
) -> None:
    assert (await scenario.submit("request-01")).status_code == 200
    scenario.repository.fail_at = "receipt_read"
    del scenario.authorizer.scope[STAFF]

    response = await scenario.submit("request-01")
    assert response.status_code == 403
    assert response.json()["data"] is None
    assert len(scenario.repository.requests) == len(scenario.repository.receipts) == 1
    scenario.assert_plan_unchanged()


async def test_receipt_write_failure_rolls_back_request_and_retry_creates_one(
    scenario: RequestScenario,
) -> None:
    scenario.repository.fail_at = "receipt_write"
    failure = await scenario.submit("request-01")
    assert failure.status_code == 500
    assert not scenario.repository.requests
    assert not scenario.repository.receipts
    scenario.assert_plan_unchanged()

    scenario.repository.fail_at = None
    assert (await scenario.submit("request-01")).status_code == 200
    assert len(scenario.repository.requests) == len(scenario.repository.receipts) == 1
    scenario.assert_plan_unchanged()
