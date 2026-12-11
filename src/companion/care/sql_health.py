"""PostgreSQL storage for daily health capture, triage, and human review."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from uuid import uuid4

from sqlalchemy import Select, func, literal, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import Grade, HealthIn, HealthList, HealthRecord, HealthReview
from companion.care.reminders import BUSINESS_TIMEZONE
from companion.care.sql_receipts import ReceiptScope
from companion.contracts.models import Page
from companion.contracts.ports import AuthContext
from companion.domain.models import HealthRecord as HealthRecordRow
from companion.platform.http import ContractError, unavailable

ElderScope = Callable[[AuthContext], Select[str | None]]

# 主诉优先于自报血压：命中即红色，不等待数值。
RED_COMPLAINTS = ("胸痛", "呼吸困难")
PENDING = ("pending_staff", "pending_doctor")
REVIEW_STATES = {
    "confirm": "resolved",
    "dismiss": "resolved",
    "follow_up": "pending_staff",
    "escalate": "pending_doctor",
}


def _record_from_row(row: HealthRecordRow) -> HealthRecord:
    return HealthRecord(
        record_id=row.record_id,
        elder_id=row.elder_id,
        thread_id=row.thread_id or "",
        systolic=row.systolic,
        diastolic=row.diastolic,
        sleep_hours=row.sleep_hours,
        mood=row.mood,
        chief_complaint=row.chief_complaint,
        recorded_at=row.recorded_at,
        source=row.source,
        missing_fields=list(row.missing_fields or []),
        grade=row.grade,
        matched_rules=list(row.matched_rules or []),
        review_state=row.review_state,
    )


def triage(body: HealthIn) -> tuple[Grade, list[str], list[str], str]:
    """Return (grade, missing_fields, matched_rules, review_state) for a self-report."""
    complaint = body.chief_complaint or ""
    if any(word in complaint for word in RED_COMPLAINTS):
        return "red", [], ["red_complaint"], "pending_doctor"
    if body.systolic is None:
        missing = ["systolic"]
        if body.diastolic is None:
            missing.append("diastolic")
        return "undetermined", missing, [], "none"
    if body.systolic >= 180:
        return "red", [], ["systolic_ge_180"], "pending_doctor"
    if body.systolic >= 160:
        return "yellow", [], ["systolic_160_179"], "pending_staff"
    return "green", [], [], "none"


@dataclass(frozen=True)
class SqlHealth:
    """Health capture and review; reads are narrowed by the elder scope in SQL."""

    sessions: async_sessionmaker[AsyncSession]
    scope: ElderScope
    authorize_thread: Callable[[str, AuthContext], Awaitable[bool]]
    clock: Callable[[], datetime]

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        if operation == "record_health":
            body = arguments["body"]
            assert isinstance(body, HealthIn)
            return await self.record_health(actor, body)
        if operation == "list_health_records":
            filters = arguments["filters"]
            elder_id = arguments["elder_id"]
            assert isinstance(filters, HealthList)
            assert isinstance(elder_id, str)
            return await self.list_records(actor, elder_id, filters)
        if operation == "review_health":
            body = arguments["body"]
            key = arguments["idempotency_key"]
            assert isinstance(body, HealthReview)
            assert isinstance(key, str)
            return await self.review(actor, body, key)
        raise unavailable()

    async def record_health(self, actor: AuthContext, body: HealthIn) -> HealthRecord:
        if actor.role != "device" or actor.identity_mode != "verified" or actor.elder_id is None:
            raise ContractError(403, "FORBIDDEN", "请先确认长者身份后再记录健康数据。")
        if not await self.authorize_thread(body.thread_id, actor):
            raise ContractError(403, "FORBIDDEN", "当前会话无权写入该长者的健康记录。")

        grade, missing, rules, review_state = triage(body)
        row = HealthRecordRow(
            record_id=f"hr_{uuid4().hex}",
            elder_id=actor.elder_id,
            thread_id=body.thread_id,
            recorded_at=self.clock(),
            # 旧列同步维护，旧读端（bp/sleep）才能看到新数据。
            bp=(
                f"{body.systolic}/{body.diastolic}"
                if body.systolic is not None and body.diastolic is not None
                else None
            ),
            sleep=body.sleep_hours,
            mood=body.mood,
            chief_complaint=body.chief_complaint,
            systolic=body.systolic,
            diastolic=body.diastolic,
            sleep_hours=body.sleep_hours,
            source="self_report",
            grade=grade,
            review_state=review_state,
            missing_fields=missing,
            matched_rules=rules,
        )
        async with self.sessions.begin() as session:
            session.add(row)
            try:
                await session.flush()
            except IntegrityError as error:
                # uq_health_records_pending_thread：一个会话至多一个待处理事项。
                raise ContractError(
                    409, "STATE_CONFLICT", "该会话已有待处理的健康事项，请先完成复核。"
                ) from error
        return _record_from_row(row)

    async def list_records(
        self, actor: AuthContext, elder_id: str, filters: HealthList
    ) -> Page[HealthRecord]:
        if actor.role != "doctor":
            raise ContractError(403, "FORBIDDEN", "仅医生可以查看健康记录。")
        query = select(HealthRecordRow).where(
            HealthRecordRow.elder_id == elder_id,
            HealthRecordRow.elder_id.in_(self.scope(actor)),
        )
        if filters.grade is not None:
            query = query.where(HealthRecordRow.grade == filters.grade)
        if filters.date_from is not None and filters.date_from != date.min:
            first = datetime.combine(filters.date_from, time.min, BUSINESS_TIMEZONE)
            query = query.where(HealthRecordRow.recorded_at >= first)
        if filters.date_to is not None and filters.date_to != date.max:
            end = datetime.combine(filters.date_to + timedelta(days=1), time.min, BUSINESS_TIMEZONE)
            query = query.where(HealthRecordRow.recorded_at < end)
        query = query.order_by(HealthRecordRow.recorded_at.desc(), HealthRecordRow.record_id)
        async with self.sessions() as session:
            total = await session.scalar(select(func.count()).select_from(query.subquery()))
            rows = (
                (await session.execute(query.limit(filters.limit).offset(filters.offset)))
                .scalars()
                .all()
            )
        return Page[HealthRecord](
            items=[_record_from_row(row) for row in rows],
            total=total or 0,
            limit=filters.limit,
            offset=filters.offset,
        )

    async def review(self, actor: AuthContext, body: HealthReview, key: str) -> HealthRecord:
        async with self.sessions.begin() as session:
            row = await session.scalar(
                select(HealthRecordRow)
                .where(
                    HealthRecordRow.thread_id == body.thread_id,
                    HealthRecordRow.review_state.in_(PENDING),
                )
                .with_for_update()
            )
            if row is None:
                raise ContractError(409, "STATE_CONFLICT", "该会话没有待处理的健康事项。")
            authorized = await session.scalar(
                select(literal(row.elder_id)).where(literal(row.elder_id).in_(self.scope(actor)))
            )
            if authorized is None:
                raise ContractError(403, "FORBIDDEN", "当前身份无权复核该长者的健康事项。")

            receipt = await ReceiptScope("review_health", body.thread_id, actor.actor_id, key).get(
                session
            )
            if receipt is not None:
                return HealthRecord.model_validate(receipt.response["result"])

            row.review_state = REVIEW_STATES[body.decision]
            result = _record_from_row(row)
            ReceiptScope("review_health", body.thread_id, actor.actor_id, key).save(
                session, body, result
            )
            return result
