"""E07: verify overdue Care orders with an in-memory transactional repository."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient

from companion.care.api import ConfirmIn, Order
from companion.care.confirmation import ConfirmationReceipt, ReminderConfirmationPort
from companion.care.missed_dose import escalate_missed_dose
from companion.care.reminders import (
    CALL_INTERVAL,
    EscalationDue,
    PlanSnapshot,
    ReminderInstance,
    next_reminder_action,
    record_adherence_outcome,
)
from companion.contracts.ports import AuthContext
from companion.main import create_app
from companion.platform.http import ContractError
from companion.tests.test_care_day01 import FakeCareAuthorizer

T = datetime(2026, 12, 7, tzinfo=UTC)
DEADLINE = T + timedelta(minutes=15)


@dataclass
class FakeClock:
    now: datetime = DEADLINE

    def __call__(self) -> datetime:
        return self.now


@dataclass
class FakeTransaction:
    reminder: ReminderInstance | None
    order: Order | None
    failure_at: str | None
    receipts: dict[tuple[str, str], ConfirmationReceipt]

    async def get_reminder(self) -> ReminderInstance | None:
        return self.reminder

    async def find_order(self) -> Order | None:
        return self.order

    async def get_or_create_order(self, candidate: Order) -> Order:
        await asyncio.sleep(0)
        if self.failure_at == "order":
            raise RuntimeError("write failed")
        if self.order is None:
            self.order = candidate
        return self.order

    async def save_reminder(self, reminder: ReminderInstance) -> None:
        if self.failure_at == "reminder":
            raise RuntimeError("write failed")
        self.reminder = reminder

    async def get_confirmation_receipt(self, actor_id: str, key: str) -> ConfirmationReceipt | None:
        if self.failure_at == "receipt_read":
            raise RuntimeError("receipt accessed before authorization")
        return self.receipts.get((actor_id, key))

    async def save_confirmation_receipt(
        self, actor_id: str, key: str, receipt: ConfirmationReceipt
    ) -> None:
        if self.failure_at == "receipt":
            raise RuntimeError("write failed")
        self.receipts[(actor_id, key)] = receipt


class FakeRepository:
    def __init__(self, reminder: ReminderInstance | None = None) -> None:
        self.reminders = {reminder.reminder_id: reminder} if reminder is not None else {}
        self.orders: dict[str, Order] = {}
        self.receipts: dict[str, dict[tuple[str, str], ConfirmationReceipt]] = {}
        self.lock = asyncio.Lock()
        self.failure_at: str | None = None

    @asynccontextmanager
    async def lock_reminder(self, reminder_id: str) -> AsyncIterator[FakeTransaction]:
        async with self.lock:
            transaction = FakeTransaction(
                self.reminders.get(reminder_id),
                self.orders.get(reminder_id),
                self.failure_at,
                self.receipts.get(reminder_id, {}).copy(),
            )
            yield transaction
            if transaction.receipts:
                self.receipts[reminder_id] = transaction.receipts
            if transaction.reminder is not None:
                self.reminders[reminder_id] = transaction.reminder
            if transaction.order is not None:
                self.orders[transaction.order.source_event_id] = transaction.order


@pytest.fixture
def reminder() -> ReminderInstance:
    return ReminderInstance(
        reminder_id="reminder_demo_01",
        plan_id="plan_demo_01",
        elder_id="elder_demo_a",
        scheduled_at=T,
        plan_version=1,
        state="waiting",
        last_outcome="not_taken",
        updated_at=T + timedelta(minutes=1),
        plan_snapshot=PlanSnapshot(
            medication_label="教学用药",
            schedule_times=("08:00",),
            starts_on=T.date(),
            ends_on=None,
            status="active",
        ),
    )


async def resolve_building(elder_id: str) -> str | None:
    assert elder_id == "elder_demo_a"
    return "building_demo_01"


async def apply_due(
    due: EscalationDue, clock: FakeClock, repository: FakeRepository
) -> Order | None:
    return await escalate_missed_dose(
        due, clock=clock, repository=repository, resolve_building=resolve_building
    )


async def test_e07_uses_original_deadline_and_returns_original_order_on_restart(
    reminder: ReminderInstance,
) -> None:
    repository = FakeRepository(reminder)
    clock = FakeClock(DEADLINE - timedelta(seconds=1))
    stale_due = EscalationDue(reminder.reminder_id, clock.now)
    assert await apply_due(stale_due, clock, repository) is None
    assert not repository.orders

    clock.now = DEADLINE
    due = next_reminder_action(
        reminder, now=clock.now, call_validity=CALL_INTERVAL, recorded_attempts=(1, 2, 3)
    )
    assert isinstance(due, EscalationDue)
    first = await apply_due(due, clock, repository)
    assert first is not None
    assert first.source_event_id == reminder.reminder_id
    assert first.elder_id == reminder.elder_id
    assert first.building_id == "building_demo_01"
    assert first.kind == "missed_dose"
    assert first.status == "open"
    assert first.version == 1
    assert first.created_at == DEADLINE
    assert repository.reminders[reminder.reminder_id].state == "escalated"
    assert repository.reminders[reminder.reminder_id].last_outcome == "not_taken"

    assert await apply_due(due, clock, repository) == first
    restarted_clock = FakeClock(DEADLINE + timedelta(minutes=3))
    assert await apply_due(due, restarted_clock, repository) == first
    assert list(repository.orders.values()) == [first]
    assert repository.reminders[reminder.reminder_id].updated_at == DEADLINE


async def test_concurrent_ticks_return_one_work_order(reminder: ReminderInstance) -> None:
    repository = FakeRepository(reminder)
    due = EscalationDue(reminder.reminder_id, DEADLINE)
    results = await asyncio.gather(
        apply_due(due, FakeClock(), repository),
        apply_due(due, FakeClock(), repository),
    )
    assert results[0] is not None
    assert results[1] == results[0]
    assert list(repository.orders.values()) == [results[0]]
    assert repository.reminders[reminder.reminder_id].state == "escalated"


async def test_stale_due_event_rechecks_confirmation(reminder: ReminderInstance) -> None:
    repository = FakeRepository(reminder)
    due = EscalationDue(reminder.reminder_id, DEADLINE)
    confirmed = record_adherence_outcome(reminder, "confirmed", now=DEADLINE)
    repository.reminders[reminder.reminder_id] = confirmed

    assert await apply_due(due, FakeClock(), repository) is None
    assert not repository.orders
    assert repository.reminders[reminder.reminder_id] == confirmed


@pytest.mark.parametrize("failure_at", ["order", "reminder"])
async def test_failed_write_rolls_back_and_can_be_retried(
    reminder: ReminderInstance, failure_at: str
) -> None:
    repository = FakeRepository(reminder)
    due = EscalationDue(reminder.reminder_id, DEADLINE)
    repository.failure_at = failure_at

    with pytest.raises(RuntimeError, match="write failed"):
        await apply_due(due, FakeClock(), repository)
    assert not repository.orders
    assert repository.reminders[reminder.reminder_id] == reminder

    repository.failure_at = None
    retry = await apply_due(due, FakeClock(DEADLINE + timedelta(seconds=5)), repository)
    assert retry is not None
    assert retry.source_event_id == reminder.reminder_id
    assert retry.created_at == DEADLINE + timedelta(seconds=5)
    assert list(repository.orders.values()) == [retry]
    assert repository.reminders[reminder.reminder_id].state == "escalated"


async def test_no_order_is_created_without_a_verified_building(reminder: ReminderInstance) -> None:
    async def missing_building(elder_id: str) -> None:
        return None

    repository = FakeRepository(reminder)
    with pytest.raises(LookupError, match="no building"):
        await escalate_missed_dose(
            EscalationDue(reminder.reminder_id, DEADLINE),
            clock=FakeClock(),
            repository=repository,
            resolve_building=missing_building,
        )
    assert not repository.orders
    assert repository.reminders[reminder.reminder_id] == reminder


ACTOR = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    identity_mode="verified",
    device_id="pad_demo_01",
    elder_id="elder_demo_a",
)
THREAD = "thread_demo_01"


async def authorize_thread(thread_id: str, actor: AuthContext) -> bool:
    return thread_id == THREAD and actor.device_id == ACTOR.device_id


def refusal(reminder: ReminderInstance) -> ConfirmIn:
    return ConfirmIn(reminder_id=reminder.reminder_id, result="refused", thread_id=THREAD)


def confirmation_port(repository: FakeRepository, clock: FakeClock) -> ReminderConfirmationPort:
    return ReminderConfirmationPort(repository, clock, resolve_building, authorize_thread)


async def test_e08_refusal_via_confirmation_http_escalates_immediately_and_keeps_one_order(
    reminder: ReminderInstance,
) -> None:
    repository = FakeRepository(reminder)
    clock = FakeClock(T + timedelta(minutes=2))
    port = confirmation_port(repository, clock)
    app = create_app(authorizer=FakeCareAuthorizer(), domain_ports={"care": port})
    path = f"/api/v1/elders/{reminder.elder_id}/medications/{reminder.plan_id}/confirm"
    headers = {"Authorization": "Bearer care-device-fixture", "Idempotency-Key": "result-01"}
    body = refusal(reminder).model_dump(mode="json")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        refused = await client.post(path, headers=headers, json=body)
        repeated = await client.post(path, headers=headers, json=body)
        conflict = await client.post(path, headers=headers, json={**body, "result": "confirmed"})
        transport_only = await client.post(
            path,
            headers={**headers, "Idempotency-Key": "delivery-01"},
            json={**body, "result": "declined"},
        )

    assert refused.status_code == repeated.status_code == 200
    assert refused.json()["data"] == repeated.json()["data"]
    assert refused.json()["data"]["state"] == "escalated"
    assert refused.json()["data"]["last_outcome"] == "refused"
    assert "plan_snapshot" not in refused.json()["data"]
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert transport_only.status_code == 422
    order = repository.orders[reminder.reminder_id]
    assert order.detail == "长者明确拒服"
    assert order.created_at == clock.now
    assert len(repository.receipts[reminder.reminder_id]) == 1

    clock.now = T + timedelta(minutes=5)
    assert (
        next_reminder_action(
            repository.reminders[reminder.reminder_id],
            now=clock.now,
            call_validity=CALL_INTERVAL,
            recorded_attempts=(1,),
        )
        is None
    )
    clock.now = DEADLINE
    due = EscalationDue(reminder.reminder_id, DEADLINE)
    assert await apply_due(due, clock, repository) == order
    assert list(repository.orders.values()) == [order]


async def test_refusal_and_timeout_share_one_order_under_concurrency(
    reminder: ReminderInstance,
) -> None:
    repository = FakeRepository(reminder)
    clock = FakeClock()
    port = confirmation_port(repository, clock)
    order, confirmed = await asyncio.gather(
        apply_due(EscalationDue(reminder.reminder_id, DEADLINE), clock, repository),
        port.confirm(refusal(reminder), reminder.elder_id, reminder.plan_id, ACTOR, "result-01"),
    )
    assert order is not None
    assert confirmed.state == "escalated"
    assert confirmed.last_outcome == "refused"
    assert list(repository.orders.values()) == [order]


async def test_refusal_after_timeout_keeps_claimed_order_unchanged(
    reminder: ReminderInstance,
) -> None:
    repository = FakeRepository(reminder)
    clock = FakeClock()
    order = await apply_due(EscalationDue(reminder.reminder_id, DEADLINE), clock, repository)
    assert order is not None
    claimed = order.model_copy(
        update={"status": "in_progress", "assignee_id": "staff_1", "version": 2}
    )
    repository.orders[reminder.reminder_id] = claimed
    port = confirmation_port(repository, clock)
    response = await port.confirm(
        refusal(reminder), reminder.elder_id, reminder.plan_id, ACTOR, "result-01"
    )
    assert response.last_outcome == "refused"
    assert repository.orders[reminder.reminder_id] == claimed


@pytest.mark.parametrize("failure_at", ["order", "reminder", "receipt"])
async def test_refusal_rolls_back_all_writes_and_can_be_retried(
    reminder: ReminderInstance, failure_at: str
) -> None:
    repository = FakeRepository(reminder)
    repository.failure_at = failure_at
    port = confirmation_port(repository, FakeClock(T + timedelta(minutes=2)))
    body = refusal(reminder)
    with pytest.raises(RuntimeError, match="write failed"):
        await port.confirm(body, reminder.elder_id, reminder.plan_id, ACTOR, "result-01")
    assert not repository.orders
    assert not repository.receipts
    assert repository.reminders[reminder.reminder_id] == reminder

    repository.failure_at = None
    response = await port.confirm(body, reminder.elder_id, reminder.plan_id, ACTOR, "result-01")
    assert response.last_outcome == "refused"
    assert len(repository.orders) == 1
    assert len(repository.receipts[reminder.reminder_id]) == 1


@pytest.mark.parametrize("fail_at", ["actor", "plan", "thread"])
async def test_invalid_scope_is_denied_before_reading_a_valid_receipt(
    reminder: ReminderInstance, fail_at: str
) -> None:
    repository = FakeRepository(reminder)
    port = confirmation_port(repository, FakeClock(T + timedelta(minutes=2)))
    body = refusal(reminder)
    await port.confirm(body, reminder.elder_id, reminder.plan_id, ACTOR, "result-01")
    repository.failure_at = "receipt_read"
    actor = ACTOR if fail_at != "actor" else ACTOR.model_copy(update={"elder_id": "elder_other"})
    plan_id = reminder.plan_id if fail_at != "plan" else "plan_other"
    if fail_at == "thread":
        body = body.model_copy(update={"thread_id": "thread_other"})

    with pytest.raises(ContractError) as error:
        await port.confirm(body, reminder.elder_id, plan_id, actor, "result-01")
    assert error.value.status_code == 403
    assert len(repository.orders) == 1


async def test_not_taken_keeps_waiting_without_creating_an_order(
    reminder: ReminderInstance,
) -> None:
    repository = FakeRepository(reminder)
    port = confirmation_port(repository, FakeClock(T + timedelta(minutes=2)))
    body = refusal(reminder).model_copy(update={"result": "not_taken"})
    result = await port.confirm(body, reminder.elder_id, reminder.plan_id, ACTOR, "result-01")

    assert result.state == "waiting"
    assert result.last_outcome == "not_taken"
    assert not repository.orders


async def test_late_confirmation_keeps_the_refusal_order_and_original_receipt(
    reminder: ReminderInstance,
) -> None:
    repository = FakeRepository(reminder)
    clock = FakeClock(T + timedelta(minutes=2))
    port = confirmation_port(repository, clock)
    body = refusal(reminder)
    original = await port.confirm(body, reminder.elder_id, reminder.plan_id, ACTOR, "refusal-01")
    order = repository.orders[reminder.reminder_id]

    clock.now = DEADLINE
    late = body.model_copy(update={"result": "confirmed"})
    result = await port.confirm(late, reminder.elder_id, reminder.plan_id, ACTOR, "late-01")
    assert result.state == "escalated"
    assert result.last_outcome == "confirmed"
    assert repository.orders[reminder.reminder_id] == order
    replay = await port.confirm(body, reminder.elder_id, reminder.plan_id, ACTOR, "refusal-01")
    assert replay == original
    assert repository.reminders[reminder.reminder_id] == result
