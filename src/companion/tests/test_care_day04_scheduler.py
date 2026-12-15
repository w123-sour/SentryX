"""Verify the Day04 scheduler with a fake clock, publisher and repository."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from companion.care.api import ConfirmIn, Plan
from companion.care.call_delivery import DeliveryReceipt, consume_call_delivery
from companion.care.reminder_job import ReminderJob
from companion.care.reminders import ReminderInstance
from companion.care.scheduler import run_once
from companion.contracts.events import CallDelivery, CallDeliveryPayload, CallStatus
from companion.tests.test_care_missed_dose import (
    ACTOR,
    THREAD,
    FakeClock,
    FakeRepository,
    T,
    confirmation_port,
    resolve_building,
)
from companion.tests.test_care_reminder_timeline import FakeCallOutbox, FakeCallPublisher

ELDER_ID = "elder_demo_a"


class SchedulerMemory(FakeRepository):
    def __init__(self, plan: Plan) -> None:
        super().__init__()
        self.plan = plan

    async def list_plans_for_date(self, business_date: date) -> list[Plan]:
        if business_date == self.plan.starts_on:
            return [self.plan]
        return []

    async def get_or_create(self, candidate: ReminderInstance) -> ReminderInstance:
        async with self.lock:
            for reminder in self.reminders.values():
                if (reminder.plan_id, reminder.scheduled_at) == (
                    candidate.plan_id,
                    candidate.scheduled_at,
                ):
                    return reminder
            self.reminders[candidate.reminder_id] = candidate
            return candidate

    async def list_waiting_reminders(self) -> list[ReminderInstance]:
        return [reminder for reminder in self.reminders.values() if reminder.state == "waiting"]


class MemoryCallOutbox(FakeCallOutbox):
    def __init__(self) -> None:
        super().__init__()
        self.receipts: dict[str, DeliveryReceipt] = {}
        self.delivery_writes = 0
        self.lock = asyncio.Lock()

    @asynccontextmanager
    async def lock_attempt(self, call_id: str) -> AsyncIterator["MemoryDeliveryAttempt | None"]:
        async with self.lock:
            if any(event.payload.call_id == call_id for event in self.events.values()):
                yield MemoryDeliveryAttempt(self, call_id)
            else:
                yield None


@dataclass
class MemoryDeliveryAttempt:
    outbox: MemoryCallOutbox
    call_id: str

    async def get_delivery(self) -> DeliveryReceipt | None:
        return self.outbox.receipts.get(self.call_id)

    async def save_delivery(self, receipt: DeliveryReceipt) -> None:
        self.outbox.receipts[self.call_id] = receipt
        self.outbox.delivery_writes += 1


class SchedulerSimulation:
    def __init__(self, plan: Plan) -> None:
        self.clock = FakeClock(T)
        self.repository = SchedulerMemory(plan)
        self.outbox = MemoryCallOutbox()
        self.publisher = FakeCallPublisher()
        self.device_id: str | None = "pad_demo_01"
        self.device_lookups: list[str] = []

    async def resolve_device(self, elder_id: str) -> str | None:
        self.device_lookups.append(elder_id)
        return self.device_id

    def delivery_event(self, status: CallStatus, reason: str | None = None) -> CallDelivery:
        call = self.publisher.sends[-1]
        return CallDelivery(
            event_id=uuid4().hex,
            occurred_at=self.clock.now,
            trace_id=call.trace_id,
            payload=CallDeliveryPayload(call_id=call.payload.call_id, status=status, reason=reason),
        )

    async def tick(self) -> datetime | None:
        return await run_once(
            clock=self.clock,
            repository=self.repository,
            resolve_device=self.resolve_device,
            resolve_building=resolve_building,
            call_validity=timedelta(minutes=1),
            outbox=self.outbox,
            publisher=self.publisher,
            trace_id="trace_demo_scheduler",
        )


@pytest.fixture
def simulation() -> SchedulerSimulation:
    return SchedulerSimulation(
        Plan(
            plan_id="plan_demo_01",
            elder_id=ELDER_ID,
            medication_label="classroom medication",
            schedule_times=["08:00"],
            starts_on=T.date(),
            version=1,
        )
    )


async def test_before_plan_time_has_no_instance_or_call(simulation: SchedulerSimulation) -> None:
    simulation.clock.now = T - timedelta(seconds=1)

    await simulation.tick()

    assert not simulation.repository.reminders
    assert not simulation.publisher.sends


async def test_job_wakes_on_first_minute_then_escalates_before_rescan(
    simulation: SchedulerSimulation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    simulation.clock.now = T - timedelta(seconds=7)
    job = ReminderJob(
        simulation.repository,
        simulation.outbox,
        simulation.publisher,
        simulation.resolve_device,
        resolve_building,
        simulation.clock,
        timedelta(seconds=30),
        timedelta(minutes=1),
    )
    scan = simulation.repository.list_plans_for_date
    deadline = T + timedelta(minutes=15)
    scans: list[tuple[datetime, int]] = []

    async def check_priority(day: date) -> list[Plan]:
        scans.append((simulation.clock.now, len(simulation.repository.orders)))
        if simulation.clock.now >= deadline:
            raise asyncio.CancelledError
        return await scan(day)

    async def advance(seconds: float) -> None:
        assert 0 < seconds <= 30
        assert simulation.clock.now < deadline
        simulation.clock.now += timedelta(seconds=seconds)

    monkeypatch.setattr(simulation.repository, "list_plans_for_date", check_priority)
    monkeypatch.setattr("companion.care.reminder_job.asyncio", SimpleNamespace(sleep=advance))
    with pytest.raises(asyncio.CancelledError):
        await job._run()
    assert scans[-1] == (deadline, 1)
    assert all(count == 0 for _, count in scans[:-1])
    assert [event.occurred_at for event in simulation.publisher.sends] == [
        T + timedelta(minutes=offset) for offset in (0, 5, 10)
    ]


async def test_repeated_ticks_at_plan_time_publish_once(simulation: SchedulerSimulation) -> None:
    await simulation.tick()
    await simulation.tick()

    (reminder,) = simulation.repository.reminders.values()
    (call,) = simulation.publisher.sends
    assert reminder.scheduled_at == T
    assert call.occurred_at == T
    assert call.payload.reference_id == reminder.reminder_id
    assert call.payload.device_id == simulation.device_id
    assert not simulation.repository.orders


async def test_scheduler_reports_next_wake_at_call_boundary(
    simulation: SchedulerSimulation,
) -> None:
    assert await simulation.tick() == T + timedelta(minutes=5)


async def test_scheduler_wakes_at_deadline_without_poll_delay(
    simulation: SchedulerSimulation,
) -> None:
    for minute in (0, 5, 10):
        simulation.clock.now = T + timedelta(minutes=minute)
        await simulation.tick()

    simulation.clock.now = T + timedelta(minutes=14, seconds=50)
    assert await simulation.tick() == T + timedelta(minutes=15)


async def test_scheduler_returns_no_wake_after_escalation(
    simulation: SchedulerSimulation,
) -> None:
    simulation.clock.now = T + timedelta(minutes=15)

    assert await simulation.tick() is None
    (reminder,) = simulation.repository.reminders.values()
    assert reminder.state == "escalated"


async def test_calls_keep_original_snapshot_after_plan_edit(
    simulation: SchedulerSimulation,
) -> None:
    original = simulation.repository.plan
    await simulation.tick()
    simulation.repository.plan = original.model_copy(
        update={"medication_label": "updated", "schedule_times": ["09:00"], "version": 2}
    )
    for minute in (5, 10):
        simulation.clock.now = T + timedelta(minutes=minute)
        await simulation.tick()

    (reminder,) = simulation.repository.reminders.values()
    assert len(simulation.publisher.sends) == 3
    for call in simulation.publisher.sends:
        assert call.payload.reference_id == reminder.reminder_id
        assert call.payload.plan_id == original.plan_id
        assert call.payload.medication_label == original.medication_label
        assert call.payload.schedule_times == original.schedule_times


async def test_concurrent_plans_keep_separate_snapshots(simulation: SchedulerSimulation) -> None:
    await simulation.tick()
    simulation.repository.plan = simulation.repository.plan.model_copy(
        update={
            "plan_id": "plan_demo_02",
            "medication_label": "second",
            "schedule_times": ["08:00", "20:00"],
        }
    )
    await simulation.tick()

    assert len(simulation.publisher.sends) == 2
    assert {call.payload.plan_id for call in simulation.publisher.sends} == {
        "plan_demo_01",
        "plan_demo_02",
    }
    for call in simulation.publisher.sends:
        reminder = simulation.repository.reminders[call.payload.reference_id]
        assert call.payload.plan_id == reminder.plan_id
        assert call.payload.medication_label == reminder.plan_snapshot.medication_label
        assert call.payload.schedule_times == list(reminder.plan_snapshot.schedule_times)


async def test_repeated_deadline_ticks_create_one_work_order(
    simulation: SchedulerSimulation,
) -> None:
    await simulation.tick()
    simulation.clock.now = T + timedelta(minutes=15)

    await simulation.tick()
    await simulation.tick()

    (reminder,) = simulation.repository.reminders.values()
    (order,) = simulation.repository.orders.values()
    assert reminder.state == "escalated"
    assert order.source_event_id == reminder.reminder_id
    assert order.created_at == simulation.clock.now
    assert order.kind == "missed_dose"
    assert len(simulation.publisher.sends) == 1


async def test_unbound_device_does_not_prevent_escalation(simulation: SchedulerSimulation) -> None:
    simulation.device_id = None
    await simulation.tick()
    simulation.clock.now = T + timedelta(minutes=15)

    await simulation.tick()

    (order,) = simulation.repository.orders.values()
    assert order.created_at == simulation.clock.now
    assert order.building_id == "building_demo_01"
    assert simulation.device_lookups == [ELDER_ID]
    assert not simulation.publisher.sends


async def test_waiting_reminder_escalates_across_shanghai_midnight(
    simulation: SchedulerSimulation,
) -> None:
    simulation.repository.plan = simulation.repository.plan.model_copy(
        update={"schedule_times": ["23:55"]}
    )
    simulation.clock.now = T + timedelta(hours=15, minutes=55)
    await simulation.tick()
    simulation.clock.now += timedelta(minutes=15)

    await simulation.tick()

    (reminder,) = simulation.repository.reminders.values()
    (order,) = simulation.repository.orders.values()
    assert order.source_event_id == reminder.reminder_id
    assert order.created_at == simulation.clock.now
    assert reminder.state == "escalated"


async def test_delivery_timeline_records_three_attempts_and_creates_one_order(
    simulation: SchedulerSimulation,
) -> None:
    receipts: tuple[tuple[CallStatus, str | None], ...] = (
        ("offline", "device_offline"),
        ("declined", "user_declined"),
        ("accepted", None),
    )
    for minutes, (status, reason) in zip((0, 5, 10), receipts, strict=True):
        simulation.clock.now = T + timedelta(minutes=minutes)
        await simulation.tick()
        simulation.clock.now += timedelta(seconds=4)
        event = simulation.delivery_event(status, reason)
        assert await consume_call_delivery(event, repository=simulation.outbox) == "updated"
        assert await consume_call_delivery(event, repository=simulation.outbox) == "ignored"
        (waiting,) = simulation.repository.reminders.values()
        assert waiting.state == "waiting"
        assert waiting.last_outcome is None
        assert not simulation.repository.orders

    delayed = simulation.delivery_event("delivered").model_copy(
        update={"occurred_at": simulation.clock.now - timedelta(seconds=1)}
    )
    assert await consume_call_delivery(delayed, repository=simulation.outbox) == "ignored"

    simulation.clock.now = T + timedelta(minutes=15)
    await simulation.tick()
    await simulation.tick()

    (reminder,) = simulation.repository.reminders.values()
    (order,) = simulation.repository.orders.values()
    calls = simulation.publisher.sends
    assert len(calls) == 3
    assert len({call.payload.call_id for call in calls}) == 3
    assert {call.payload.reference_id for call in calls} == {reminder.reminder_id}
    assert [call.occurred_at for call in calls] == [
        T + timedelta(minutes=minutes) for minutes in (0, 5, 10)
    ]
    recorded = [(r.status, r.reason) for r in simulation.outbox.receipts.values()]
    assert recorded == (list(receipts))
    assert simulation.outbox.delivery_writes == 3
    assert reminder.state == "escalated"
    assert order.source_event_id == reminder.reminder_id
    assert order.kind == "missed_dose"
    assert order.created_at == simulation.clock.now


async def test_delivery_before_publish_ack_and_retry_reuse_same_call(
    simulation: SchedulerSimulation,
) -> None:
    simulation.publisher.lose_first_ack = True
    with pytest.raises(TimeoutError, match="acknowledgement"):
        await simulation.tick()
    first = simulation.publisher.sends[0]

    event = simulation.delivery_event("delivered")
    assert await consume_call_delivery(event, repository=simulation.outbox) == "updated"
    assert not simulation.outbox.published

    simulation.clock.now += timedelta(seconds=15)
    await simulation.tick()

    assert simulation.publisher.sends == [first, first]
    assert simulation.outbox.published == {first.event_id}
    assert await consume_call_delivery(event, repository=simulation.outbox) == "ignored"
    assert simulation.outbox.delivery_writes == 1


async def test_accepted_call_followed_by_confirmation_stops_retries(
    simulation: SchedulerSimulation,
) -> None:
    await simulation.tick()
    accepted = simulation.delivery_event("accepted")
    await consume_call_delivery(accepted, repository=simulation.outbox)
    (reminder,) = simulation.repository.reminders.values()
    simulation.clock.now = T + timedelta(minutes=1)

    confirmation = confirmation_port(simulation.repository, simulation.clock)
    confirmed = await confirmation.confirm(
        ConfirmIn(reminder_id=reminder.reminder_id, result="confirmed", thread_id=THREAD),
        reminder.elder_id,
        reminder.plan_id,
        ACTOR,
        "confirmed-demo-01",
    )
    for minutes in (5, 10, 15):
        simulation.clock.now = T + timedelta(minutes=minutes)
        await simulation.tick()

    assert confirmed.state == "confirmed"
    assert confirmed.last_outcome == "confirmed"
    assert len(simulation.publisher.sends) == 1
    assert not simulation.repository.orders


async def test_unknown_call_has_no_effect_and_free_text_reason_is_discarded(
    simulation: SchedulerSimulation,
) -> None:
    await simulation.tick()
    event = simulation.delivery_event("failed", "untrusted free text")
    unknown = event.model_copy(
        update={"payload": event.payload.model_copy(update={"call_id": "unknown_demo_call"})}
    )
    assert await consume_call_delivery(unknown, repository=simulation.outbox) == "unknown_call"
    assert not simulation.outbox.receipts

    assert await consume_call_delivery(event, repository=simulation.outbox) == "updated"
    receipt = simulation.outbox.receipts[event.payload.call_id]
    assert receipt.occurred_at == event.occurred_at
    assert receipt.reason is None


async def test_nonterminal_receipts_ignore_replays_and_older_states(
    simulation: SchedulerSimulation,
) -> None:
    await simulation.tick()
    delivered = simulation.delivery_event("delivered")
    simulation.clock.now += timedelta(seconds=5)
    offline = simulation.delivery_event("offline", "device_offline")
    assert await consume_call_delivery(offline, repository=simulation.outbox) == "updated"
    assert await consume_call_delivery(delivered, repository=simulation.outbox) == "ignored"

    simulation.clock.now += timedelta(seconds=5)
    replay = simulation.delivery_event("offline", "device_offline")
    assert await consume_call_delivery(replay, repository=simulation.outbox) == "ignored"
    assert simulation.outbox.delivery_writes == 1


async def test_failed_reminder_does_not_block_other_reminders_in_job_mode(
    simulation: SchedulerSimulation,
    caplog: pytest.LogCaptureFixture,
) -> None:
    await simulation.tick()
    (first,) = simulation.repository.reminders.values()
    second = first.model_copy(
        update={
            "reminder_id": "reminder_demo_02",
            "elder_id": "elder_demo_b",
            "plan_id": "plan_demo_02",
        }
    )
    await simulation.repository.get_or_create(second)
    simulation.clock.now += timedelta(minutes=5)

    async def resolve_device_for_tick(elder_id: str) -> str:
        if elder_id == first.elder_id:
            raise TimeoutError("simulated device lookup failure")
        return "pad_demo_02"

    await run_once(
        clock=simulation.clock,
        repository=simulation.repository,
        resolve_device=resolve_device_for_tick,
        resolve_building=resolve_building,
        call_validity=timedelta(minutes=1),
        outbox=simulation.outbox,
        publisher=simulation.publisher,
        trace_id="trace_demo_scheduler",
        continue_on_reminder_error=True,
    )

    assert "Care reminder processing failed" in caplog.text
    assert [event.payload.reference_id for event in simulation.publisher.sends] == [
        first.reminder_id,
        second.reminder_id,
    ]
