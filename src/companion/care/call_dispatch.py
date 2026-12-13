"""Reserve reminder calls and publish the persisted event to signaling."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Protocol
from uuid import uuid4

from companion.care.reminders import (
    CALL_INTERVAL,
    CallDue,
    EscalationDue,
    ReminderInstance,
    next_reminder_action,
)
from companion.contracts.events import CallRequested, CallRequestedPayload


class CallOutbox(Protocol):
    async def reserve_pending(
        self, due: CallDue, create_event: Callable[[], CallRequested | None]
    ) -> CallRequested | None:
        """Atomically reserve by (reference_id, attempt_no), including the full event.

        Return the original event for a pending reservation and None for a published one.
        The factory can return None to skip creating an already expired reservation.
        """
        ...

    async def mark_published(self, event_id: str) -> None:
        """Idempotently record that the publisher acknowledged the event."""
        ...


class CallPublisher(Protocol):
    async def publish(self, event: CallRequested) -> None:
        """Publish to signaling and return after transport acknowledgment."""
        ...


async def dispatch_reminder(
    reminder: ReminderInstance,
    *,
    device_id: str,
    trace_id: str,
    clock: Callable[[], datetime],
    call_validity: timedelta,
    outbox: CallOutbox,
    publisher: CallPublisher,
) -> EscalationDue | None:
    """Send due calls for a reminder and a device binding resolved by the caller."""
    if call_validity <= timedelta(0):
        raise ValueError("call_validity must be positive")

    now = clock()
    # Find the current slot. A pending event uses the expiry saved when it was reserved.
    due = next_reminder_action(reminder, now=now, call_validity=CALL_INTERVAL, recorded_attempts=())
    if due is None or isinstance(due, EscalationDue):
        return due

    def create_event() -> CallRequested | None:
        expires_at = min(due.expires_at, due.due_at + call_validity)
        if clock() >= expires_at:
            return None
        return CallRequested(
            event_id=uuid4().hex,
            occurred_at=now,
            trace_id=trace_id,
            payload=CallRequestedPayload(
                call_id=uuid4().hex,
                device_id=device_id,
                purpose="medication",
                reference_id=due.reference_id,
                expires_at=expires_at,
                plan_id=reminder.plan_id,
                medication_label=reminder.plan_snapshot.medication_label,
                schedule_times=list(reminder.plan_snapshot.schedule_times),
            ),
        )

    event = await outbox.reserve_pending(due, create_event)
    if event is None or event.payload.device_id != device_id or clock() >= event.payload.expires_at:
        return None
    await publisher.publish(event)
    await outbox.mark_published(event.event_id)
    return None
