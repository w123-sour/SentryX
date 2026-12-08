"""Create due reminder instances from the Care medication plan contract."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Protocol
from uuid import uuid4

from companion.care.api import Plan, Reminder
from companion.contracts.models import Status

# Current Asia/Shanghai business time is UTC+08:00, including on Windows without tzdata.
BUSINESS_TIMEZONE = timezone(timedelta(hours=8), "Asia/Shanghai")


@dataclass(frozen=True)
class PlanSnapshot:
    medication_label: str
    schedule_times: tuple[str, ...]
    starts_on: date
    ends_on: date | None
    status: Status


class ReminderInstance(Reminder, frozen=True):
    plan_snapshot: PlanSnapshot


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
    if now.utcoffset() is None:
        raise ValueError("now must include a timezone")

    if plan.status != "active" or business_date < plan.starts_on:
        return []
    if plan.ends_on is not None and business_date > plan.ends_on:
        return []

    now_utc = now.astimezone(UTC)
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
