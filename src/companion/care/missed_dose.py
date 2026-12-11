"""Turn an overdue reminder into one Care work order."""

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4

from companion.care.api import Order
from companion.care.reminders import BUSINESS_TIMEZONE, EscalationDue, ReminderInstance


class MissedDoseTransaction(Protocol):
    async def get_reminder(self) -> ReminderInstance | None: ...

    async def find_order(self) -> Order | None: ...

    async def get_or_create_order(self, candidate: Order) -> Order:
        """Insert by unique source_event_id or return the existing order."""
        ...

    async def save_reminder(self, reminder: ReminderInstance) -> None: ...


class MissedDoseRepository(Protocol):
    def lock_reminder(self, reminder_id: str) -> AbstractAsyncContextManager[MissedDoseTransaction]:
        """Lock the reminder for the unit of work and commit or roll back both writes."""
        ...


async def escalate_missed_dose(
    due: EscalationDue,
    *,
    clock: Callable[[], datetime],
    repository: MissedDoseRepository,
    resolve_building: Callable[[str], Awaitable[str | None]],
) -> Order | None:
    """Process a trusted schedule result using the latest state and original deadline."""
    async with repository.lock_reminder(due.reference_id) as transaction:
        reminder = await transaction.get_reminder()
        if reminder is None:
            return None

        now = clock()
        if now.utcoffset() is None:
            raise ValueError("clock must include a timezone")
        now = now.astimezone(UTC)
        if now < reminder.escalation_deadline:
            return None

        if reminder.state != "waiting":
            return await transaction.find_order()

        scheduled = reminder.scheduled_at.astimezone(BUSINESS_TIMEZONE)
        deadline = reminder.escalation_deadline.astimezone(BUSINESS_TIMEZONE)
        detail = (
            f"{scheduled:%Y-%m-%d %H:%M} 开始提醒，至 {deadline:%Y-%m-%d %H:%M} 未收到服药确认。"
        )
        order = await ensure_missed_dose_order(transaction, reminder, now, detail, resolve_building)
        await transaction.save_reminder(
            reminder.model_copy(update={"state": "escalated", "updated_at": now})
        )
        return order


async def ensure_missed_dose_order(
    transaction: MissedDoseTransaction,
    reminder: ReminderInstance,
    now: datetime,
    detail: str,
    resolve_building: Callable[[str], Awaitable[str | None]],
) -> Order:
    """Reuse the source order without overwriting an existing order's state or details."""
    order = await transaction.find_order()
    if order is not None:
        return order

    building_id = await resolve_building(reminder.elder_id)
    if building_id is None:
        raise LookupError("no building resolved for the reminder")
    return await transaction.get_or_create_order(
        Order(
            order_id=uuid4().hex,
            source_event_id=reminder.reminder_id,
            elder_id=reminder.elder_id,
            building_id=building_id,
            kind="missed_dose",
            status="open",
            detail=detail,
            created_at=now,
            version=1,
        )
    )
