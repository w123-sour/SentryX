"""Authorized Care confirmation and refusal escalation."""

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from companion.care.api import ConfirmIn
from companion.care.missed_dose import MissedDoseTransaction, ensure_missed_dose_order
from companion.care.reminders import ReminderInstance, record_adherence_outcome
from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError, unavailable


@dataclass(frozen=True)
class ConfirmationReceipt:
    request: ConfirmIn
    response: ReminderInstance


class ConfirmationTransaction(MissedDoseTransaction, Protocol):
    async def get_confirmation_receipt(
        self, actor_id: str, key: str
    ) -> ConfirmationReceipt | None: ...

    async def save_confirmation_receipt(
        self, actor_id: str, key: str, receipt: ConfirmationReceipt
    ) -> None: ...


class ConfirmationRepository(Protocol):
    def lock_reminder(
        self, reminder_id: str
    ) -> AbstractAsyncContextManager[ConfirmationTransaction]:
        """Use the same lock as scheduled escalation and commit all writes together."""
        ...


@dataclass(frozen=True)
class ReminderConfirmationPort:
    repository: ConfirmationRepository
    clock: Callable[[], datetime]
    resolve_building: Callable[[str], Awaitable[str | None]]
    authorize_thread: Callable[[str, AuthContext], Awaitable[bool]]

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        if operation != "confirm_reminder":
            raise unavailable()
        body = arguments["body"]
        elder_id = arguments["elder_id"]
        plan_id = arguments["plan_id"]
        key = arguments["idempotency_key"]
        assert isinstance(body, ConfirmIn)
        assert isinstance(elder_id, str)
        assert isinstance(plan_id, str)
        assert isinstance(key, str)
        return await self.confirm(body, elder_id, plan_id, actor, key)

    async def confirm(
        self, body: ConfirmIn, elder_id: str, plan_id: str, actor: AuthContext, key: str
    ) -> ReminderInstance:
        if (
            actor.role != "device"
            or actor.identity_mode != "verified"
            or actor.elder_id != elder_id
        ):
            raise ContractError(403, "FORBIDDEN", "当前身份无权确认此提醒。")

        async with self.repository.lock_reminder(body.reminder_id) as transaction:
            reminder = await transaction.get_reminder()
            if (
                reminder is None
                or reminder.elder_id != elder_id
                or reminder.plan_id != plan_id
                or not await self.authorize_thread(body.thread_id, actor)
            ):
                raise ContractError(403, "FORBIDDEN", "当前身份无权确认此提醒。")

            previous = await transaction.get_confirmation_receipt(actor.actor_id, key)
            if previous is not None:
                if previous.request != body:
                    raise ContractError(
                        409, "IDEMPOTENCY_CONFLICT", "同一去重编号对应的操作内容不一致。"
                    )
                return previous.response

            now = self.clock()
            if now.utcoffset() is None:
                raise ValueError("clock must include a timezone")
            now = now.astimezone(UTC)
            updated = reminder
            if body.result == "refused" and reminder.state != "confirmed":
                await ensure_missed_dose_order(
                    transaction, reminder, now, "长者明确拒服", self.resolve_building
                )
                updated = reminder.model_copy(
                    update={"state": "escalated", "last_outcome": "refused", "updated_at": now}
                )
            elif reminder.state == "waiting":
                if body.result in ("confirmed", "not_taken"):
                    updated = record_adherence_outcome(reminder, body.result, now=now)
                elif reminder.last_outcome != "unclear":
                    updated = reminder.model_copy(
                        update={"last_outcome": "unclear", "updated_at": now}
                    )
            elif reminder.state == "escalated" and body.result == "confirmed":
                updated = reminder.model_copy(
                    update={"last_outcome": "confirmed", "updated_at": now}
                )
            if updated is not reminder:
                await transaction.save_reminder(updated)
            await transaction.save_confirmation_receipt(
                actor.actor_id, key, ConfirmationReceipt(body, updated)
            )
            return updated
