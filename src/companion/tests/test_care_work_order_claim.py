"""E08: claim a refusal work order through the Care HTTP endpoint."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient, Response

from companion.care.api import Order
from companion.care.reminders import ReminderInstance
from companion.care.work_orders import ClaimReceipt, WorkOrderClaimPort
from companion.contracts.ports import AuthContext, DeviceLoginIn, LoginIn, LoginOut, PersonaRef
from companion.main import create_app
from companion.tests.test_care_missed_dose import (
    ACTOR,
    FakeClock,
    FakeRepository,
    T,
    confirmation_port,
    refusal,
)
from companion.tests.test_care_missed_dose import (
    reminder as reminder,
)

STAFF_A = "staff_demo_a"
STAFF_B = "staff_demo_b"
OUTSIDE_STAFF = "staff_other"


@dataclass
class FakeClaimTransaction:
    order: Order | None
    receipts: dict[tuple[str, str], ClaimReceipt]
    fail_at: str | None

    async def get_order(self) -> Order | None:
        return self.order

    async def get_claim_receipt(self, actor_id: str, key: str) -> ClaimReceipt | None:
        if self.fail_at == "receipt_read":
            raise RuntimeError("read before resource authorization")
        return self.receipts.get((actor_id, key))

    async def claim_open(self, expected_version: int, actor_id: str) -> Order | None:
        await asyncio.sleep(0)
        order = self.order
        if order is None or order.status != "open" or order.version != expected_version:
            return None
        self.order = order.model_copy(
            update={
                "status": "in_progress",
                "assignee_id": actor_id,
                "version": order.version + 1,
            }
        )
        return self.order

    async def save_claim_receipt(self, actor_id: str, key: str, receipt: ClaimReceipt) -> None:
        if self.fail_at == "receipt_write":
            raise RuntimeError("receipt unavailable")
        self.receipts[(actor_id, key)] = receipt


class FakeClaimRepository:
    def __init__(self, orders: dict[str, Order], lock: asyncio.Lock) -> None:
        self.orders = orders
        self.lock = lock
        self.receipts: dict[str, dict[tuple[str, str], ClaimReceipt]] = {}
        self.fail_at: str | None = None

    @asynccontextmanager
    async def claim_transaction(self, order_id: str) -> AsyncIterator[FakeClaimTransaction]:
        async with self.lock:
            current = next(
                (item for item in self.orders.values() if item.order_id == order_id), None
            )
            tx = FakeClaimTransaction(current, self.receipts.get(order_id, {}).copy(), self.fail_at)
            yield tx
            if tx.order is not None:
                self.orders[tx.order.source_event_id] = tx.order
            if tx.receipts:
                self.receipts[order_id] = tx.receipts


class FakeClaimAuthorizer:
    def __init__(self, building_id: str) -> None:
        self.buildings = {
            STAFF_A: building_id,
            STAFF_B: building_id,
            OUTSIDE_STAFF: "building_other",
        }

    async def persona_for(self, actor: AuthContext) -> PersonaRef | None:
        return None

    async def authenticate(self, token: str) -> AuthContext | None:
        if token not in {STAFF_A, STAFF_B, OUTSIDE_STAFF}:
            return None
        return AuthContext(actor_id=token, role="staff", identity_mode="generic")

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        return operation == "claim_work_order"

    async def authorize_building(self, actor: AuthContext, building_id: str) -> bool:
        return self.buildings.get(actor.actor_id) == building_id

    async def login(self, payload: LoginIn) -> LoginOut | None:
        return None

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        return None


@dataclass
class ClaimScenario:
    repository: FakeClaimRepository
    authorizer: FakeClaimAuthorizer
    order: Order
    client: AsyncClient

    async def claim(self, actor_id: str, key: str, version: int = 1) -> Response:
        return await self.client.post(
            f"/api/v1/work-orders/{self.order.order_id}/claim",
            headers={"Authorization": f"Bearer {actor_id}", "Idempotency-Key": key},
            json={"expected_version": version},
        )


@pytest.fixture
async def scenario(reminder: ReminderInstance) -> AsyncIterator[ClaimScenario]:
    missed_dose = FakeRepository(reminder)
    confirmation = confirmation_port(missed_dose, FakeClock(T + timedelta(minutes=2)))
    await confirmation.confirm(
        refusal(reminder), reminder.elder_id, reminder.plan_id, ACTOR, "refuse-01"
    )
    order = missed_dose.orders[reminder.reminder_id]
    repository = FakeClaimRepository(missed_dose.orders, missed_dose.lock)
    authorizer = FakeClaimAuthorizer(order.building_id)
    app = create_app(
        authorizer=authorizer,
        domain_ports={"care": WorkOrderClaimPort(repository, authorizer.authorize_building)},
    )
    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="https://test"
    ) as client:
        yield ClaimScenario(repository, authorizer, order, client)


async def test_e08_two_authorized_staff_can_only_claim_once(scenario: ClaimScenario) -> None:
    responses = await asyncio.gather(
        scenario.claim(STAFF_A, "claim-a"), scenario.claim(STAFF_B, "claim-b")
    )
    assert sorted(response.status_code for response in responses) == [200, 409]
    winner, loser = sorted(
        zip((STAFF_A, STAFF_B), responses, strict=True), key=lambda outcome: outcome[1].status_code
    )
    assert loser[1].json()["error"]["code"] == "STATE_CONFLICT"
    stored = scenario.repository.orders[scenario.order.source_event_id]
    assert len(scenario.repository.orders) == 1
    assert stored.status == "in_progress"
    assert stored.assignee_id == winner[0]
    assert stored.version == 2
    assert winner[1].json()["data"] == stored.model_dump(mode="json")
    assert len(scenario.repository.receipts[scenario.order.order_id]) == 1


async def test_claim_replay_returns_receipt_and_changed_version_conflicts(
    scenario: ClaimScenario,
) -> None:
    result = await scenario.claim(STAFF_A, "claim-a")
    replay = await scenario.claim(STAFF_A, "claim-a")
    conflicting = await scenario.claim(STAFF_A, "claim-a", version=2)
    assert result.status_code == replay.status_code == 200
    assert result.json()["data"] == replay.json()["data"]
    assert conflicting.status_code == 409
    assert conflicting.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert scenario.repository.orders[scenario.order.source_event_id].version == 2
    assert len(scenario.repository.receipts[scenario.order.order_id]) == 1


async def test_outside_or_revoked_staff_cannot_read_the_receipt(scenario: ClaimScenario) -> None:
    success = await scenario.claim(STAFF_A, "claim-a")
    scenario.repository.fail_at = "receipt_read"
    outside = await scenario.claim(OUTSIDE_STAFF, "claim-a")
    del scenario.authorizer.buildings[STAFF_A]
    revoked = await scenario.claim(STAFF_A, "claim-a")

    assert success.status_code == 200
    for response in (outside, revoked):
        assert response.status_code == 403
        assert response.json()["data"] is None
    assert scenario.repository.orders[scenario.order.source_event_id].assignee_id == STAFF_A


async def test_open_order_with_wrong_version_cannot_be_claimed(scenario: ClaimScenario) -> None:
    result = await scenario.claim(STAFF_A, "claim-a", version=2)
    assert result.status_code == 409
    assert result.json()["error"]["code"] == "STATE_CONFLICT"
    assert scenario.repository.orders[scenario.order.source_event_id] == scenario.order
    assert not scenario.repository.receipts


async def test_claim_rolls_back_when_receipt_write_fails(scenario: ClaimScenario) -> None:
    scenario.repository.fail_at = "receipt_write"
    failed = await scenario.claim(STAFF_A, "claim-a")
    assert failed.status_code == 500
    assert scenario.repository.orders[scenario.order.source_event_id] == scenario.order
    assert not scenario.repository.receipts

    scenario.repository.fail_at = None
    retry = await scenario.claim(STAFF_A, "claim-a")
    assert retry.status_code == 200
    assert retry.json()["data"]["version"] == 2
    assert len(scenario.repository.receipts[scenario.order.order_id]) == 1
