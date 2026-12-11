"""PostgreSQL transactions for Care medication plan change requests and reviews."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import Change, ChangeIn, ChangeReview, Plan
from companion.care.sql_receipts import ReceiptScope
from companion.care.sql_reminders import plan_from_row
from companion.contracts.ports import AuthContext
from companion.domain.models import MedicationPlan, MedicationPlanChange
from companion.platform.http import ContractError, unavailable


class PostgresPlanChangeRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    @asynccontextmanager
    async def request_transaction(
        self,
        actor_id: str,
        key: str,
    ) -> AsyncIterator["PlanChangeSubmission"]:
        scope = ReceiptScope("request_plan_change", None, actor_id, key)
        async with self.sessions.begin() as session:
            # A submission has no target row yet. Serialize only this actor/key for the transaction.
            await session.execute(
                select(
                    func.pg_advisory_xact_lock(
                        func.hashtextextended(f"care:request_plan_change:{actor_id}:{key}", 0),
                    )
                )
            )
            yield PlanChangeSubmission(session, scope)


@dataclass
class PlanChangeSubmission:
    session: AsyncSession
    scope: ReceiptScope

    async def get_plan(self, plan_id: str) -> Plan | None:
        row = await self.session.get(MedicationPlan, plan_id, with_for_update=True)
        if row is None:
            return None
        try:
            return plan_from_row(row)
        except ValidationError:
            return None

    async def get_receipt(self) -> Change | None:
        receipt = await self.scope.get(self.session)
        return Change.model_validate(receipt.response["result"]) if receipt else None

    async def insert_request(self, change: Change) -> None:
        values = change.model_dump(exclude={"changes"})
        values["changes"] = change.changes.model_dump(mode="json", exclude_unset=True)
        self.session.add(MedicationPlanChange(**values))

    async def save_receipt(self, change: Change) -> None:
        request = ChangeIn.model_validate(
            change.model_dump(include=set(ChangeIn.model_fields), exclude_unset=True),
        )
        self.scope.save(self.session, request, change)


@dataclass(frozen=True)
class PostgresPlanReviewPort:
    sessions: async_sessionmaker[AsyncSession]
    authorize_elder: Callable[[AuthContext, str], Awaitable[bool]]
    clock: Callable[[], datetime]

    async def execute(
        self,
        operation: str,
        actor: AuthContext,
        arguments: dict[str, object],
    ) -> object:
        if operation != "review_plan_change":
            raise unavailable()
        change_id = arguments["change_id"]
        body = arguments["body"]
        key = arguments["idempotency_key"]
        assert isinstance(change_id, str)
        assert isinstance(body, ChangeReview)
        assert isinstance(key, str)
        return await self.review(change_id, body, actor, key)

    async def review(
        self,
        change_id: str,
        body: ChangeReview,
        actor: AuthContext,
        key: str,
    ) -> Change:
        if actor.role != "doctor":
            raise ContractError(403, "FORBIDDEN", "当前身份无权审批此用药变更。")
        async with self.sessions.begin() as session:
            row = await session.get(MedicationPlanChange, change_id, with_for_update=True)
            if row is None or not await self.authorize_elder(actor, row.elder_id):
                raise ContractError(403, "FORBIDDEN", "当前身份无权审批此用药变更。")

            scope = ReceiptScope("review_plan_change", change_id, actor.actor_id, key)
            receipt = await scope.get(session)
            if receipt is not None:
                if ChangeReview.model_validate(receipt.response["request"]) != body:
                    raise ContractError(
                        409, "IDEMPOTENCY_CONFLICT", "同一去重编号对应的操作内容不一致。"
                    )
                return Change.model_validate(receipt.response["result"])

            if row.status != "pending":
                raise ContractError(409, "STATE_CONFLICT", "用药变更已处理。")
            if body.decision == "approve":
                plan = await session.get(MedicationPlan, row.plan_id, with_for_update=True)
                if (
                    plan is None
                    or plan.elder_id != row.elder_id
                    or plan.version != row.base_plan_version
                ):
                    raise ContractError(409, "STATE_CONFLICT", "用药计划版本已变化，请重新提交。")
                try:
                    current = plan_from_row(plan)
                    updated = Plan.model_validate(
                        {
                            **current.model_dump(),
                            **row.changes,
                            "version": current.version + 1,
                        }
                    )
                except ValidationError as exc:
                    raise ContractError(
                        409, "STATE_CONFLICT", "变更与当前用药计划不兼容。"
                    ) from exc
                plan.medication_label = plan.drug_name = updated.medication_label
                plan.schedule_times = updated.schedule_times
                plan.schedule = {**plan.schedule, "times": updated.schedule_times}
                plan.starts_on = plan.start_date = updated.starts_on
                plan.ends_on = plan.end_date = updated.ends_on
                plan.status = updated.status
                plan.version = updated.version

            row.status = "approved" if body.decision == "approve" else "rejected"
            row.reviewed_at = self.clock()
            row.reviewed_by = actor.actor_id
            row.review_note = body.note
            result = Change.model_validate(row, from_attributes=True)
            scope.save(session, body, result)
            return result
