"""Verify the Day02 reminder timeline with a controlled clock."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from companion.care.call_dispatch import dispatch_reminder
from companion.care.reminders import (
    CallDue,
    EscalationDue,
    PlanSnapshot,
    ReminderInstance,
    next_reminder_action,
    record_adherence_outcome,
)
from companion.contracts.events import CallRequested

T = datetime(2026, 12, 7, tzinfo=UTC)
CALL_VALIDITY = timedelta(minutes=1)


@dataclass
class FakeClock:
    now: datetime = T

    def advance(self, delta: timedelta) -> None:
        self.now += delta


@pytest.fixture
def reminder() -> ReminderInstance:
    return ReminderInstance(
        reminder_id="reminder_demo_01",
        plan_id="plan_demo_01",
        elder_id="elder_demo_a",
        scheduled_at=T,
        plan_version=1,
        state="waiting",
        last_outcome=None,
        updated_at=T,
        plan_snapshot=PlanSnapshot(
            medication_label="教学用药",
            schedule_times=("08:00",),
            starts_on=T.date(),
            ends_on=None,
            status="active",
        ),
    )


def test_not_taken_keeps_retry_and_confirmation_stops_timeline(reminder: ReminderInstance) -> None:
    clock = FakeClock()
    recorded_attempts: set[int] = set()
    first = next_reminder_action(
        reminder, now=clock.now, call_validity=CALL_VALIDITY, recorded_attempts=recorded_attempts
    )
    assert first == CallDue(reminder.reminder_id, 1, T, T + CALL_VALIDITY)
    recorded_attempts.add(1)
    assert (
        next_reminder_action(
            reminder,
            now=clock.now,
            call_validity=CALL_VALIDITY,
            recorded_attempts=recorded_attempts,
        )
        is None
    )

    clock.advance(timedelta(seconds=20))
    waiting = record_adherence_outcome(reminder, "not_taken", now=clock.now)
    assert waiting.state == "waiting"
    assert waiting.last_outcome == "not_taken"
    assert waiting.updated_at == clock.now

    clock.advance(timedelta(minutes=4, seconds=40))
    second = next_reminder_action(
        waiting, now=clock.now, call_validity=CALL_VALIDITY, recorded_attempts=recorded_attempts
    )
    assert second == CallDue(reminder.reminder_id, 2, clock.now, clock.now + CALL_VALIDITY)
    recorded_attempts.add(2)

    clock.advance(timedelta(seconds=30))
    confirmed = record_adherence_outcome(waiting, "confirmed", now=clock.now)
    assert confirmed.state == confirmed.last_outcome == "confirmed"
    assert confirmed.updated_at == clock.now
    assert confirmed.scheduled_at == T
    assert confirmed.plan_snapshot == reminder.plan_snapshot

    for delta in (timedelta(minutes=4, seconds=30), timedelta(minutes=5)):
        clock.advance(delta)
        assert (
            next_reminder_action(
                confirmed,
                now=clock.now,
                call_validity=CALL_VALIDITY,
                recorded_attempts=recorded_attempts,
            )
            is None
        )
    assert record_adherence_outcome(confirmed, "not_taken", now=clock.now) == confirmed


@pytest.mark.parametrize(
    ("seconds", "attempt_no"),
    [
        (-1, None),
        (0, 1),
        (59, 1),
        (60, None),
        (299, None),
        (300, 2),
        (599, None),
        (600, 3),
        (660, None),
        (899, None),
    ],
)
def test_exact_attempt_boundaries_and_expired_slots(
    reminder: ReminderInstance, seconds: int, attempt_no: int | None
) -> None:
    action = next_reminder_action(
        reminder,
        now=T + timedelta(seconds=seconds),
        call_validity=CALL_VALIDITY,
        recorded_attempts=(),
    )
    if attempt_no is None:
        assert action is None
    else:
        due_at = T + timedelta(minutes=(attempt_no - 1) * 5)
        assert action == CallDue(reminder.reminder_id, attempt_no, due_at, due_at + CALL_VALIDITY)


@pytest.mark.parametrize("seconds", [900, 901, 1800])
def test_timeout_uses_original_deadline_even_after_restart(
    reminder: ReminderInstance, seconds: int
) -> None:
    action = next_reminder_action(
        reminder,
        now=T + timedelta(seconds=seconds),
        call_validity=CALL_VALIDITY,
        recorded_attempts=(),
    )
    assert action == EscalationDue(reminder.reminder_id, T + timedelta(minutes=15))


def test_long_call_validity_cannot_overlap_the_next_slot(reminder: ReminderInstance) -> None:
    action = next_reminder_action(
        reminder,
        now=T + timedelta(minutes=10),
        call_validity=timedelta(minutes=10),
        recorded_attempts=(1, 2),
    )
    assert action == CallDue(
        reminder.reminder_id, 3, T + timedelta(minutes=10), T + timedelta(minutes=15)
    )


def test_replayed_not_taken_keeps_first_timestamp(reminder: ReminderInstance) -> None:
    waiting = record_adherence_outcome(reminder, "not_taken", now=T)
    assert record_adherence_outcome(waiting, "not_taken", now=T + timedelta(seconds=1)) == waiting


class FakeCallOutbox:
    def __init__(self) -> None:
        self.events: dict[tuple[str, int], CallRequested] = {}
        self.published: set[str] = set()

    async def reserve_pending(
        self, due: CallDue, create_event: Callable[[], CallRequested | None]
    ) -> CallRequested | None:
        key = (due.reference_id, due.attempt_no)
        event = self.events.get(key)
        if event is None:
            event = create_event()
            if event is not None:
                self.events[key] = event
        if event is None or event.event_id in self.published:
            return None
        return event

    async def mark_published(self, event_id: str) -> None:
        self.published.add(event_id)


class FakeCallPublisher:
    def __init__(self, *, lose_first_ack: bool = False) -> None:
        self.lose_first_ack = lose_first_ack
        self.sends: list[CallRequested] = []

    async def publish(self, event: CallRequested) -> None:
        self.sends.append(event.model_copy(deep=True))
        if self.lose_first_ack:
            self.lose_first_ack = False
            raise TimeoutError("signaling acknowledgement lost")


@dataclass
class CallSimulation:
    clock: FakeClock
    outbox: FakeCallOutbox
    publisher: FakeCallPublisher

    async def dispatch(
        self,
        reminder: ReminderInstance,
        *,
        device_id: str = "pad_demo_01",
        trace_id: str = "trace_demo_01",
        call_validity: timedelta = CALL_VALIDITY,
    ) -> EscalationDue | None:
        return await dispatch_reminder(
            reminder,
            device_id=device_id,
            trace_id=trace_id,
            clock=lambda: self.clock.now,
            call_validity=call_validity,
            outbox=self.outbox,
            publisher=self.publisher,
        )


def start_call_simulation() -> CallSimulation:
    return CallSimulation(FakeClock(), FakeCallOutbox(), FakeCallPublisher(lose_first_ack=True))


async def test_lost_ack_replays_exact_event_then_next_slot_creates_new_call(
    reminder: ReminderInstance,
) -> None:
    simulation = start_call_simulation()
    with pytest.raises(TimeoutError, match="acknowledgement"):
        await simulation.dispatch(reminder)
    first = simulation.publisher.sends[0]
    assert simulation.outbox.events == {(reminder.reminder_id, 1): first}
    assert not simulation.outbox.published
    assert first.event_type == "call.requested.v1"
    assert first.occurred_at == T
    assert first.payload.device_id == "pad_demo_01"
    assert first.payload.purpose == "medication"
    assert first.payload.reference_id == reminder.reminder_id
    assert first.payload.expires_at == T + CALL_VALIDITY

    simulation.clock.advance(timedelta(seconds=30))
    await simulation.dispatch(reminder, trace_id="trace_retry", call_validity=timedelta(seconds=10))
    await simulation.dispatch(reminder)
    assert simulation.publisher.sends == [first, first]
    assert simulation.outbox.published == {first.event_id}

    simulation.clock.advance(timedelta(minutes=4, seconds=30))
    await simulation.dispatch(reminder)
    simulation.clock.advance(timedelta(minutes=5))
    await simulation.dispatch(reminder)

    attempts = list(simulation.outbox.events.values())
    assert len(attempts) == 3
    assert len({event.payload.call_id for event in attempts}) == 3
    assert len({event.event_id for event in attempts}) == 3
    assert {event.payload.reference_id for event in attempts} == {reminder.reminder_id}
    assert [event.occurred_at for event in attempts] == [
        T,
        T + timedelta(minutes=5),
        T + timedelta(minutes=10),
    ]
    assert len(simulation.publisher.sends) == 4

    simulation.clock.advance(timedelta(minutes=5))
    assert await simulation.dispatch(reminder) == EscalationDue(
        reminder.reminder_id, T + timedelta(minutes=15)
    )
    assert len(simulation.publisher.sends) == 4


async def test_expired_original_event_is_not_replayed_or_replaced(
    reminder: ReminderInstance,
) -> None:
    simulation = start_call_simulation()
    with pytest.raises(TimeoutError):
        await simulation.dispatch(reminder)
    original = simulation.publisher.sends[0]

    simulation.clock.advance(CALL_VALIDITY)
    await simulation.dispatch(reminder, call_validity=timedelta(minutes=2))
    assert simulation.publisher.sends == [original]
    assert simulation.outbox.events == {(reminder.reminder_id, 1): original}

    simulation.clock.advance(timedelta(minutes=4))
    await simulation.dispatch(reminder)
    assert len(simulation.publisher.sends) == 2


async def test_late_tick_does_not_reserve_an_already_expired_call(
    reminder: ReminderInstance,
) -> None:
    simulation = start_call_simulation()
    simulation.clock.advance(CALL_VALIDITY)
    await simulation.dispatch(reminder)
    assert not simulation.outbox.events
    assert not simulation.publisher.sends


async def test_binding_change_blocks_replay_and_confirmation_stops_calls(
    reminder: ReminderInstance,
) -> None:
    simulation = start_call_simulation()
    with pytest.raises(TimeoutError):
        await simulation.dispatch(reminder)

    simulation.clock.advance(timedelta(seconds=10))
    await simulation.dispatch(reminder, device_id="pad_demo_02")
    confirmed = record_adherence_outcome(reminder, "confirmed", now=simulation.clock.now)
    await simulation.dispatch(confirmed)

    simulation.clock.advance(timedelta(minutes=4, seconds=50))
    await simulation.dispatch(confirmed)
    simulation.clock.advance(timedelta(minutes=10))
    assert await simulation.dispatch(confirmed) is None
    assert len(simulation.publisher.sends) == 1
    assert len(simulation.outbox.events) == 1
