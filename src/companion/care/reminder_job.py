"""Run Care reminder passes sequentially for the lifetime of an application."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from companion.care.call_dispatch import CallOutbox, CallPublisher
from companion.care.missed_dose import escalate_missed_dose
from companion.care.reminders import EscalationDue
from companion.care.scheduler import SchedulerRepository, run_once

LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReminderJob:
    repository: SchedulerRepository
    outbox: CallOutbox
    publisher: CallPublisher
    resolve_device: Callable[[str], Awaitable[str | None]]
    resolve_building: Callable[[str], Awaitable[str | None]]
    clock: Callable[[], datetime]
    poll_interval: timedelta
    call_validity: timedelta

    def __post_init__(self) -> None:
        if self.poll_interval <= timedelta(0) or self.call_validity <= timedelta(0):
            raise ValueError("poll_interval and call_validity must be positive")

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        task = asyncio.create_task(self._run(), name="care-reminders")
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _run(self) -> None:
        deadlines: list[EscalationDue] = []
        while True:
            started = self.clock()
            trace_id = uuid4().hex
            wake: datetime | None = None
            # Known deadlines take priority over the full plan scan. The locked
            # transaction still checks the actual clock and latest confirmation.
            for due in deadlines:
                if self.clock() < due.due_at:
                    break
                try:
                    await escalate_missed_dose(
                        due,
                        clock=self.clock,
                        repository=self.repository,
                        resolve_building=self.resolve_building,
                    )
                except Exception as error:
                    LOG.error(
                        "Care escalation failed trace_id=%s error_type=%s",
                        trace_id,
                        type(error).__name__,
                    )
            try:
                upcoming: list[EscalationDue] = []
                wake = await run_once(
                    clock=self.clock,
                    repository=self.repository,
                    resolve_device=self.resolve_device,
                    resolve_building=self.resolve_building,
                    call_validity=self.call_validity,
                    outbox=self.outbox,
                    publisher=self.publisher,
                    trace_id=trace_id,
                    continue_on_reminder_error=True,
                    deadlines=upcoming,
                )
                deadlines = sorted(upcoming, key=lambda item: item.due_at)
            except Exception as error:
                LOG.error(
                    "Care reminder pass failed trace_id=%s error_type=%s",
                    trace_id,
                    type(error).__name__,
                )
            # Never sleep past the next call slot or the escalation deadline,
            # otherwise a 30-second scan can miss the 15-minute SLA boundary.
            # Plan times have minute precision. Wake at the next boundary even
            # before the first reminder instance has been materialized.
            now = self.clock()
            next_minute = started.replace(second=0, microsecond=0) + timedelta(minutes=1)
            target = min(now + self.poll_interval, next_minute)
            if wake is not None:
                target = min(target, wake)
            if deadlines and deadlines[0].due_at > now:
                target = min(target, deadlines[0].due_at)
            await asyncio.sleep(max(0.0, (target - self.clock()).total_seconds()))
