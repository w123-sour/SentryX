"""PostgreSQL storage for medication plans and change-request reads."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import Select, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import Change, ChangeList, Plan, PlanIn, PlanList, PlanPatch
from companion.care.sql_receipts import ReceiptScope
from companion.contracts.models import Page
from companion.contracts.ports import AuthContext
from companion.domain.models import MedicationPlan, MedicationPlanChange
from companion.platform.http import ContractError, unavailable

ElderScope = Callable[[AuthContext], Select[str | None]]


class _PlanUpdateRecord(BaseModel):
    elder_id: str
    version: int
    before: dict[str, Any]
    after: dict[str, Any]
    trace_id: str | None


def _plan_from_row(row: MedicationPlan) -> Plan:
    times = row.schedule_times or (row.schedule or {}).get("times") or []
    return Plan(
        plan_id=row.plan_id,
        elder_id=row.elder_id,
        medication_label=row.medication_label,
        schedule_times=times,
        starts_on=row.starts_on or row.start_date,
        ends_on=row.ends_on,
        status=row.status,
        version=row.version,
    )


def _change_from_row(row: MedicationPlanChange) -> Change:
    return Change(
        change_id=row.change_id,
        elder_id=row.elder_id,
        plan_id=row.plan_id,
        base_plan_version=row.base_plan_version,
        changes=row.changes,
        reason=row.reason,
        requested_by=row.requested_by,
        status=row.status,
        requested_at=row.requested_at,
        reviewed_by=row.reviewed_by,
        reviewed_at=row.reviewed_at,
        review_note=row.review_note,
    )


@dataclass(frozen=True)
class SqlPlans:
    """Medication plan reads and writes; every query is narrowed by the elder scope."""

    sessions: async_sessionmaker[AsyncSession]
    scope: ElderScope

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        if operation == "list_plans":
            filters = arguments["filters"]
            elder_id = arguments.get("elder_id")
            assert isinstance(filters, PlanList)
            assert elder_id is None or isinstance(elder_id, str)
            return await self.list_plans(actor, elder_id, filters)
        if operation == "list_plan_changes":
            filters = arguments["filters"]
            assert isinstance(filters, ChangeList)
            return await self.list_plan_changes(actor, filters)
        if operation == "create_plan":
            body = arguments["body"]
            elder_id = arguments["elder_id"]
            assert isinstance(body, PlanIn)
            assert isinstance(elder_id, str)
            return await self.create_plan(actor, elder_id, body)
        if operation == "update_plan":
            body = arguments["body"]
            elder_id, plan_id = arguments["elder_id"], arguments["plan_id"]
            assert isinstance(body, PlanPatch)
            assert isinstance(elder_id, str) and isinstance(plan_id, str)
            trace_id = arguments.get("trace_id")
            return await self.update_plan(
                actor,
                elder_id,
                plan_id,
                body,
                trace_id=trace_id if isinstance(trace_id, str) else None,
            )
        raise unavailable()

    async def list_plans(
        self, actor: AuthContext, elder_id: str | None, filters: PlanList
    ) -> Page[Plan]:
        query = select(MedicationPlan).where(MedicationPlan.elder_id.in_(self.scope(actor)))
        if elder_id is not None:
            query = query.where(MedicationPlan.elder_id == elder_id)
        if filters.status is not None:
            query = query.where(MedicationPlan.status == filters.status)
        query = query.order_by(MedicationPlan.starts_on.desc().nullslast(), MedicationPlan.plan_id)
        async with self.sessions() as session:
            total = await session.scalar(select(func.count()).select_from(query.subquery()))
            rows = (
                (await session.execute(query.limit(filters.limit).offset(filters.offset)))
                .scalars()
                .all()
            )
        return Page[Plan](
            items=[_plan_from_row(row) for row in rows],
            total=total or 0,
            limit=filters.limit,
            offset=filters.offset,
        )

    async def list_plan_changes(self, actor: AuthContext, filters: ChangeList) -> Page[Change]:
        query = select(MedicationPlanChange).where(
            MedicationPlanChange.elder_id.in_(self.scope(actor))
        )
        if filters.status is not None:
            query = query.where(MedicationPlanChange.status == filters.status)
        if filters.elder_id is not None:
            query = query.where(MedicationPlanChange.elder_id == filters.elder_id)
        query = query.order_by(
            MedicationPlanChange.requested_at.desc(), MedicationPlanChange.change_id
        )
        async with self.sessions() as session:
            total = await session.scalar(select(func.count()).select_from(query.subquery()))
            rows = (
                (await session.execute(query.limit(filters.limit).offset(filters.offset)))
                .scalars()
                .all()
            )
        return Page[Change](
            items=[_change_from_row(row) for row in rows],
            total=total or 0,
            limit=filters.limit,
            offset=filters.offset,
        )

    async def create_plan(self, actor: AuthContext, elder_id: str, body: PlanIn) -> Plan:
        if actor.role != "doctor":
            raise ContractError(403, "FORBIDDEN", "仅医生可以新建用药计划。")
        if not await self._authorized(actor, elder_id):
            raise ContractError(403, "FORBIDDEN", "当前身份无权为该长者维护用药计划。")
        row = MedicationPlan(
            plan_id=f"plan_{uuid4().hex}",
            elder_id=elder_id,
            # 旧列 NOT NULL：与契约字段同名值同步，避免 0008 遗留列违约。
            drug_name=body.medication_label,
            dose="按医嘱",
            schedule={"times": body.schedule_times},
            start_date=body.starts_on,
            end_date=body.ends_on,
            medication_label=body.medication_label,
            schedule_times=body.schedule_times,
            starts_on=body.starts_on,
            ends_on=body.ends_on,
            status=body.status,
            version=1,
        )
        async with self.sessions.begin() as session:
            session.add(row)
            await session.flush()
        return _plan_from_row(row)

    async def update_plan(
        self,
        actor: AuthContext,
        elder_id: str,
        plan_id: str,
        body: PlanPatch,
        *,
        trace_id: str | None = None,
    ) -> Plan:
        if actor.role != "doctor":
            raise ContractError(403, "FORBIDDEN", "仅医生可以修改用药计划。")
        async with self.sessions.begin() as session:
            row = await session.scalar(
                select(MedicationPlan)
                .where(
                    MedicationPlan.plan_id == plan_id,
                    MedicationPlan.elder_id == elder_id,
                )
                .with_for_update()
            )
            if row is None:
                raise ContractError(404, "NOT_FOUND", "用药计划不存在。")
            if not await self._authorized(actor, row.elder_id):
                raise ContractError(403, "FORBIDDEN", "当前身份无权修改该长者的用药计划。")
            if row.version != body.expected_version:
                raise ContractError(409, "VERSION_CONFLICT", "计划已被修改，请刷新后重试。")

            changes: dict[str, Any] = body.model_dump(
                exclude_unset=True, exclude={"expected_version"}
            )
            fields = set(changes)
            before = _plan_from_row(row).model_dump(mode="json", include=fields)
            if "medication_label" in changes:
                row.medication_label = changes["medication_label"]
                row.drug_name = changes["medication_label"]
            if "schedule_times" in changes:
                row.schedule_times = changes["schedule_times"]
                row.schedule = {"times": changes["schedule_times"]}
            if "starts_on" in changes:
                row.starts_on = changes["starts_on"]
                row.start_date = changes["starts_on"]
            if "ends_on" in changes:
                row.ends_on = changes["ends_on"]
                row.end_date = changes["ends_on"]
            if "status" in changes:
                row.status = changes["status"]
            row.version += 1
            updated = _plan_from_row(row)
            # One receipt per committed plan version. PATCH still rejects stale versions.
            ReceiptScope("update_plan", plan_id, actor.actor_id, f"version-{row.version}").save(
                session,
                body,
                _PlanUpdateRecord(
                    elder_id=elder_id,
                    version=row.version,
                    before=before,
                    after=updated.model_dump(mode="json", include=fields),
                    trace_id=trace_id,
                ),
            )
            return updated

    async def _authorized(self, actor: AuthContext, elder_id: str) -> bool:
        async with self.sessions() as session:
            found = await session.scalar(
                select(literal(elder_id)).where(literal(elder_id).in_(self.scope(actor)))
            )
            return found is not None
