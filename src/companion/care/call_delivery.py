"""Consume trusted voice delivery receipts for reserved medication calls."""

import logging
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from companion.contracts.events import CallDelivery, CallStatus

logger = logging.getLogger(__name__)
TERMINAL_STATUSES = frozenset({"accepted", "declined", "expired", "failed"})
SAFE_REASON_CODES = frozenset(
    {"device_offline", "user_declined", "expired", "timeout", "transport_error"}
)


@dataclass(frozen=True)
class DeliveryReceipt:
    event_id: str
    status: CallStatus
    occurred_at: datetime
    reason: str | None


class DeliveryAttemptTransaction(Protocol):
    async def get_delivery(self) -> DeliveryReceipt | None: ...

    async def save_delivery(self, receipt: DeliveryReceipt) -> None: ...


class CallDeliveryRepository(Protocol):
    def lock_attempt(
        self, call_id: str
    ) -> AbstractAsyncContextManager[DeliveryAttemptTransaction | None]:
        """Lock a reserved call, including unpublished attempts, or yield None for unknown IDs."""
        ...


async def consume_call_delivery(
    event: CallDelivery, *, repository: CallDeliveryRepository
) -> Literal["updated", "ignored", "unknown_call"]:
    """Record delivery separately from publisher acknowledgment and medication confirmation."""
    payload = event.payload
    async with repository.lock_attempt(payload.call_id) as attempt:
        if attempt is None:
            logger.debug("Unknown call_id=%s trace_id=%s", payload.call_id, event.trace_id)
            return "unknown_call"

        previous = await attempt.get_delivery()
        if previous is not None:
            if previous.event_id == event.event_id or previous.status in TERMINAL_STATUSES:
                return "ignored"
            if (
                payload.status not in TERMINAL_STATUSES
                and event.occurred_at <= previous.occurred_at
            ):
                return "ignored"

        # Signaling may supply free text. Persist only allowlisted diagnostic codes.
        reason = payload.reason
        if reason is not None and reason not in SAFE_REASON_CODES:
            reason = None
        if previous is not None and (previous.status, previous.reason) == (payload.status, reason):
            return "ignored"

        await attempt.save_delivery(
            DeliveryReceipt(event.event_id, payload.status, event.occurred_at, reason)
        )
        return "updated"
