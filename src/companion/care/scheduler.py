"""Run one scheduling pass for medication reminders."""

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime, timedelta
from typing import Protocol

from companion.care.api import Plan
from companion.care.call_dispatch import CallOutbox, CallPublisher, dispatch_reminder
from companion.care.missed_dose import MissedDoseRepository, escalate_missed_dose
from companion.care.reminders import (
    BUSINESS_TIMEZONE,
    CALL_INTERVAL,
    EscalationDue,
    ReminderInstance,
    ReminderRepository,
    ensure_due_reminders,
)

LOG = logging.getLogger(__name__)


class SchedulerRepository(ReminderRepository, MissedDoseRepository, Protocol):
    async def list_plans_for_date(self, business_date: date) -> Sequence[Plan]: ...

    async def list_waiting_reminders(self) -> Sequence[ReminderInstance]:
        """Return waiting reminders across all business dates."""
        ...


async def run_once(
    *,
    clock: Callable[[], datetime],
    repository: SchedulerRepository,
    resolve_device: Callable[[str], Awaitable[str | None]],
    resolve_building: Callable[[str], Awaitable[str | None]],
    call_validity: timedelta,
    outbox: CallOutbox,
    publisher: CallPublisher,
    trace_id: str,
    continue_on_reminder_error: bool = False,
    deadlines: list[EscalationDue] | None = None,
) -> datetime | None:
    """Materialize today's due plans, process reminders, and return the next wake time.

    The next wake is the earliest call slot boundary or escalation deadline that is
    still in the future. Callers may sleep at most their own poll interval, but a
    shorter sleep keeps a 30-second scan from missing the 15-minute deadline.
    """
    now = clock()
    if now.utcoffset() is None:
        raise ValueError("clock must include a timezone")
    if call_validity <= timedelta(0):
        raise ValueError("call_validity must be positive")

    business_date = now.astimezone(BUSINESS_TIMEZONE).date()
    for plan in await repository.list_plans_for_date(business_date):
        await ensure_due_reminders(plan, business_date, now=now, repository=repository)

    waiting = await repository.list_waiting_reminders()
    for reminder in waiting:
        try:
            await _process_reminder(
                reminder,
                clock=clock,
                repository=repository,
                resolve_device=resolve_device,
                resolve_building=resolve_building,
                call_validity=call_validity,
                outbox=outbox,
                publisher=publisher,
                trace_id=trace_id,
            )
        except Exception as error:
            if not continue_on_reminder_error:
                raise
            LOG.error(
                "Care reminder processing failed trace_id=%s error_type=%s",
                trace_id,
                type(error).__name__,
            )

    next_wake: datetime | None = None
    for reminder in waiting:
        candidates: list[datetime] = []
        deadline = reminder.escalation_deadline
        if deadline > now:
            if deadlines is not None:
                deadlines.append(EscalationDue(reminder.reminder_id, deadline))
            candidates.append(deadline)
            if reminder.scheduled_at > now:
                candidates.append(reminder.scheduled_at)
            else:
                elapsed = now - reminder.scheduled_at
                slot = int(elapsed // CALL_INTERVAL)
                candidates.append(reminder.scheduled_at + CALL_INTERVAL * (slot + 1))
        for candidate in candidates:
            if candidate > now and (next_wake is None or candidate < next_wake):
                next_wake = candidate
    return next_wake


async def _process_reminder(
    reminder: ReminderInstance,
    *,
    clock: Callable[[], datetime],
    repository: SchedulerRepository,
    resolve_device: Callable[[str], Awaitable[str | None]],
    resolve_building: Callable[[str], Awaitable[str | None]],
    call_validity: timedelta,
    outbox: CallOutbox,
    publisher: CallPublisher,
    trace_id: str,
) -> None:
    deadline = reminder.escalation_deadline
    due = None
    if clock() < deadline:
        device_id = await resolve_device(reminder.elder_id)
        if device_id is not None:
            due = await dispatch_reminder(
                reminder,
                device_id=device_id,
                trace_id=trace_id,
                clock=clock,
                call_validity=call_validity,
                outbox=outbox,
                publisher=publisher,
            )

    # A missing device must not block escalation, even if lookup straddled the deadline.
    if due is None and clock() >= deadline:
        due = EscalationDue(reminder.reminder_id, deadline)
    if due is not None:
        await escalate_missed_dose(
            due, clock=clock, repository=repository, resolve_building=resolve_building
        )
