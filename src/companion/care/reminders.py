"""Create reminder instances and evaluate their business schedules."""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Literal, Protocol
from uuid import uuid4

from companion.care.api import Plan, Reminder
from companion.contracts.models import Status

# Current Asia/Shanghai business time is UTC+08:00, including on Windows without tzdata.
BUSINESS_TIMEZONE = timezone(timedelta(hours=8), "Asia/Shanghai")
CALL_INTERVAL = timedelta(minutes=5)
CALL_ATTEMPTS = 3


@dataclass(frozen=True)
class PlanSnapshot:
    medication_label: str
    schedule_times: tuple[str, ...]
    starts_on: date
    ends_on: date | None
    status: Status


class ReminderInstance(Reminder, frozen=True):
    plan_snapshot: PlanSnapshot

    @property
    def escalation_deadline(self) -> datetime:
        return self.scheduled_at + CALL_INTERVAL * CALL_ATTEMPTS


class ReminderRepository(Protocol):
    async def get_or_create(self, candidate: ReminderInstance) -> ReminderInstance:
        """Atomically insert by (plan_id, scheduled_at) or return the existing instance."""
        ...


async def ensure_due_reminders(
    plan: Plan,
    business_date: date,
    *,
    now: datetime,
    repository: ReminderRepository,
) -> list[ReminderInstance]:
    """Materialize the occurrences due on the requested Shanghai business day."""
    now_utc = _aware_utc(now)

    if plan.status != "active" or business_date < plan.starts_on:
        return []
    if plan.ends_on is not None and business_date > plan.ends_on:
        return []

    snapshot = PlanSnapshot(
        medication_label=plan.medication_label,
        schedule_times=tuple(plan.schedule_times),
        starts_on=plan.starts_on,
        ends_on=plan.ends_on,
        status=plan.status,
    )
    instances = []
    for slot in sorted(snapshot.schedule_times):
        scheduled_at = datetime.combine(business_date, time.fromisoformat(slot), BUSINESS_TIMEZONE)
        scheduled_at = scheduled_at.astimezone(UTC)
        if scheduled_at > now_utc:
            break
        candidate = ReminderInstance(
            reminder_id=uuid4().hex,
            plan_id=plan.plan_id,
            elder_id=plan.elder_id,
            scheduled_at=scheduled_at,
            plan_version=plan.version,
            state="waiting",
            last_outcome=None,
            updated_at=now_utc,
            plan_snapshot=snapshot,
        )
        instances.append(await repository.get_or_create(candidate))
    return instances


@dataclass(frozen=True)
class CallDue:
    reference_id: str
    attempt_no: int
    due_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class EscalationDue:
    reference_id: str
    due_at: datetime


def next_reminder_action(
    reminder: ReminderInstance,
    *,
    now: datetime,
    call_validity: timedelta,
    recorded_attempts: Collection[int],
) -> CallDue | EscalationDue | None:
    """Evaluate the original schedule using attempts already reserved for this reminder."""
    now = _aware_utc(now)
    if call_validity <= timedelta(0):
        raise ValueError("call_validity must be positive")
    if reminder.state != "waiting":
        return None

    elapsed = now - reminder.scheduled_at
    if elapsed < timedelta(0):
        return None
    slot = elapsed // CALL_INTERVAL
    if slot >= CALL_ATTEMPTS:
        return EscalationDue(reminder.reminder_id, reminder.escalation_deadline)

    attempt_no = slot + 1
    due_at = reminder.scheduled_at + CALL_INTERVAL * slot
    expires_at = due_at + min(CALL_INTERVAL, call_validity)
    if attempt_no in recorded_attempts or now >= expires_at:
        return None
    return CallDue(reminder.reminder_id, attempt_no, due_at, expires_at)


def record_adherence_outcome(
    reminder: ReminderInstance,
    result: Literal["confirmed", "not_taken"],
    *,
    now: datetime,
) -> ReminderInstance:
    """Update an awaiting reminder after an authenticated confirmation decision."""
    now = _aware_utc(now)
    if reminder.state != "waiting" or reminder.last_outcome == result:
        return reminder
    return reminder.model_copy(
        update={
            "state": "confirmed" if result == "confirmed" else "waiting",
            "last_outcome": result,
            "updated_at": now,
        }
    )


def _aware_utc(value: datetime) -> datetime:
    if value.utcoffset() is None:
        raise ValueError("now must include a timezone")
    return value.astimezone(UTC)
