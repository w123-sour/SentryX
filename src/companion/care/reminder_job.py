"""Run Care reminder passes sequentially for the lifetime of an application."""

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from companion.care.call_dispatch import CallOutbox, CallPublisher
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
        while True:
            trace_id = uuid4().hex
            wake: datetime | None = None
            try:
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
                )
            except Exception as error:
                LOG.error(
                    "Care reminder pass failed trace_id=%s error_type=%s",
                    trace_id,
                    type(error).__name__,
                )
            # Never sleep past the next call slot or the escalation deadline,
            # otherwise a 30-second scan can miss the 15-minute SLA boundary.
            delay = self.poll_interval.total_seconds()
            if wake is not None:
                delay = min(delay, max(0.0, (wake - self.clock()).total_seconds()))
            await asyncio.sleep(delay)
