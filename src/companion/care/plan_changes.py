"""Record staff plan-change requests for later review."""

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import uuid4

from companion.care.api import Change, ChangeIn, Plan
from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError, unavailable


class PlanChangeRequestTransaction(Protocol):
    async def get_plan(self, plan_id: str) -> Plan | None: ...

    async def get_receipt(self) -> Change | None:
        """Return the original submission response, even after the request is reviewed."""
        ...

    async def insert_request(self, change: Change) -> None:
        """Persist only the explicitly supplied patch fields, including any explicit null."""
        ...

    async def save_receipt(self, change: Change) -> None: ...


class PlanChangeRequestRepository(Protocol):
    def request_transaction(
        self, actor_id: str, key: str
    ) -> AbstractAsyncContextManager[PlanChangeRequestTransaction]:
        """Serialize each actor's submission key and commit the request and receipt together."""
        ...


@dataclass(frozen=True)
class PlanChangeRequestPort:
    repository: PlanChangeRequestRepository
    authorize_elder: Callable[[AuthContext, str], Awaitable[bool]]
    clock: Callable[[], datetime]

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        if operation != "request_plan_change":
            raise unavailable()
        body = arguments["body"]
        key = arguments["idempotency_key"]
        assert isinstance(body, ChangeIn)
        assert isinstance(key, str)
        return await self.submit(body, actor, key)

    async def submit(self, body: ChangeIn, actor: AuthContext, key: str) -> Change:
        if actor.role != "staff":
            raise ContractError(403, "FORBIDDEN", "当前身份无权申请用药变更。")

        async with self.repository.request_transaction(actor.actor_id, key) as transaction:
            plan = await transaction.get_plan(body.plan_id)
            if (
                plan is None
                or plan.elder_id != body.elder_id
                or not await self.authorize_elder(actor, plan.elder_id)
            ):
                raise ContractError(403, "FORBIDDEN", "当前身份无权申请此计划的变更。")

            # Preserve the difference between an omitted end date and an explicit clear.
            requested = body.model_dump(exclude_unset=True)
            previous = await transaction.get_receipt()
            if previous is not None:
                if (
                    previous.model_dump(include=set(ChangeIn.model_fields), exclude_unset=True)
                    != requested
                ):
                    raise ContractError(
                        409, "IDEMPOTENCY_CONFLICT", "同一去重编号对应的操作内容不一致。"
                    )
                return previous

            change = Change(
                elder_id=plan.elder_id,
                plan_id=plan.plan_id,
                base_plan_version=body.base_plan_version,
                changes=body.changes.model_copy(deep=True),
                reason=body.reason,
                change_id=uuid4().hex,
                requested_by=actor.actor_id,
                status="pending",
                requested_at=self.clock(),
            )
            await transaction.insert_request(change)
            await transaction.save_receipt(change)
            return change
