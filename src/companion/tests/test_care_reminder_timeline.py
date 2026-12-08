"""Verify the Day02 reminder timeline with a controlled clock."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest

from companion.care.reminders import (
    CallDue,
    EscalationDue,
    PlanSnapshot,
    ReminderInstance,
    next_reminder_action,
    record_adherence_outcome,
)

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
