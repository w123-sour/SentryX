"""PostgreSQL storage for daily health capture, triage, and human review."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from hashlib import sha256
from uuid import uuid4

from sqlalchemy import Select, func, literal, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import (
    Grade,
    HealthIn,
    HealthList,
    HealthRecord,
    HealthReview,
    HealthSession,
    OrderIn,
    PendingHealthReview,
)
from companion.care.hospital import HospitalPort, SimulatedHospital
from companion.care.reminders import BUSINESS_TIMEZONE
from companion.care.sql_receipts import ReceiptScope
from companion.care.sql_work_orders import lock_source, merge_order
from companion.contracts.models import Page
from companion.contracts.ports import AuthContext
from companion.domain.models import CareIdempotencyReceipt, ConversationThread, WorkOrder
from companion.domain.models import HealthRecord as HealthRecordRow
from companion.platform.api import Listing
from companion.platform.http import ContractError, unavailable

ElderScope = Callable[[AuthContext], Select[str | None]]
BuildingOfRoom = Callable[[str], Awaitable[str | None]]

# 主诉优先于自报血压：命中即红色，不等待数值。
RED_COMPLAINTS = ("胸痛", "呼吸困难", "胸口疼", "喘不上气")
# 否定表达（“没有胸痛”“无呼吸困难”）不能仅凭关键词判红。
NEGATIONS = ("没有", "并没有", "没", "无", "不", "否认", "未")
NEGATION_FILLERS = ("明显的", "明显", "任何", "什么", "一点", "太", "再")
MISSING_FIELDS = ("systolic", "diastolic", "sleep_hours", "mood", "chief_complaint")
PENDING = ("pending_staff", "pending_doctor")
REVIEW_STATES = {
    "confirm": "resolved",
    "dismiss": "resolved",
    "escalate": "pending_doctor",
}
# 黄色先由负责楼栋的护工首审；红色只由绑定医生处理，护工不得越级确认。
REVIEWER_ROLE = {"pending_staff": "staff", "pending_doctor": "doctor"}
# 模拟医院按稳定业务事件（记录号）去重，不依赖浏览器生成的幂等键。
HOSPITAL_OPERATION = "hospital_request"
HOSPITAL_ACTOR = "simulated_hospital"
HOSPITAL_KEY = "confirm"


def _record_from_row(
    row: HealthRecordRow,
    *,
    order_id: str | None = None,
    hospital_receipt: str | None = None,
) -> HealthRecord:
    return HealthRecord(
        record_id=row.record_id,
        elder_id=row.elder_id,
        thread_id=row.thread_id,
        source_event_id=row.source_event_id,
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
        order_id=order_id,
        hospital_receipt=hospital_receipt,
    )


def _review_response(actor: AuthContext, record: HealthRecord) -> HealthRecord:
    """Staff receipts, including older replays, must not reveal the self-report."""
    if actor.role != "staff":
        return record
    return record.model_copy(
        update={
            **dict.fromkeys(MISSING_FIELDS),
            "source_event_id": None,
            "matched_rules": [],
            "missing_fields": [],
        }
    )


def _missing_fields(body: HealthIn) -> list[str]:
    """缺项按契约字段口径列全，缺项不填 0，也不当作正常值。"""
    absent: list[str] = []
    if body.systolic is None:
        absent.append("systolic")
    if body.diastolic is None:
        absent.append("diastolic")
    if body.sleep_hours is None:
        absent.append("sleep_hours")
    if not (body.mood or "").strip():
        absent.append("mood")
    if not (body.chief_complaint or "").strip():
        absent.append("chief_complaint")
    return absent


def _negated(complaint: str, word: str) -> bool:
    """判断主诉里的红色关键词是否被前置否定词修饰（“没有胸痛”）。"""
    start = 0
    while True:
        index = complaint.find(word, start)
        if index < 0:
            return False
        prefix = complaint[max(0, index - 6) : index]
        for filler in NEGATION_FILLERS:
            prefix = prefix.replace(filler, "")
        if any(prefix.endswith(negation) for negation in NEGATIONS):
            return True
        start = index + len(word)


def _red_complaint(complaint: str | None) -> bool:
    text = complaint or ""
    return any(word in text and not _negated(text, word) for word in RED_COMPLAINTS)


def triage(body: HealthIn) -> tuple[Grade, list[str], list[str], str]:
    """Return (grade, missing_fields, matched_rules, review_state) for a self-report."""
    missing = _missing_fields(body)
    if _red_complaint(body.chief_complaint):
        return "red", missing, ["red_complaint"], "pending_doctor"
    if body.systolic is None:
        return "undetermined", missing, [], "none"
    if body.systolic >= 180:
        return "red", missing, ["systolic_ge_180"], "pending_doctor"
    if body.systolic >= 160:
        return "yellow", missing, ["systolic_160_179"], "pending_staff"
    return "green", missing, [], "none"


@dataclass(frozen=True)
class SqlHealth:
    """Health capture and review; reads are narrowed by the elder scope in SQL."""

    sessions: async_sessionmaker[AsyncSession]
    scope: ElderScope
    authorize_thread: Callable[[str, AuthContext], Awaitable[bool]]
    clock: Callable[[], datetime]
    building_of_room: BuildingOfRoom | None = None
    hospital: HospitalPort | None = None
    verify_health_source: Callable[[str, int | None, str, str], bool] | None = None

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        if operation == "start_health_session":
            return await self.start_health_session(actor)
        if operation == "record_health":
            body = arguments["body"]
            assert isinstance(body, HealthIn)
            return await self.record_health(actor, body)
        if operation == "list_pending_health_reviews":
            page = arguments["filters"]
            assert isinstance(page, Listing)
            return await self.pending_reviews(actor, page)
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

    async def start_health_session(self, actor: AuthContext) -> HealthSession:
        if (
            actor.role != "device"
            or actor.identity_mode != "verified"
            or actor.elder_id is None
            or actor.device_id is None
        ):
            raise ContractError(403, "FORBIDDEN", "请先确认长者身份。")
        thread = HealthSession(thread_id=f"health-{uuid4().hex}", elder_id=actor.elder_id)
        async with self.sessions.begin() as session:
            session.add(
                ConversationThread(
                    thread_id=thread.thread_id,
                    elder_id=actor.elder_id,
                    device_id=actor.device_id,
                    started_at=self.clock(),
                    identity_source=actor.identity_mode,
                )
            )
        return thread

    async def record_health(self, actor: AuthContext, body: HealthIn) -> HealthRecord:
        if actor.role != "device" or actor.identity_mode != "verified" or actor.elder_id is None:
            raise ContractError(403, "FORBIDDEN", "请先确认长者身份后再记录健康数据。")
        source = body.source_event_id
        if source and (
            not actor.device_id
            or not self.verify_health_source
            or not self.verify_health_source(
                actor.device_id, actor.binding_version, source, body.chief_complaint or ""
            )
        ):
            raise ContractError(403, "FORBIDDEN", "无法核验健康来源事件。")
        active = await self.authorize_thread(body.thread_id, actor)

        grade, missing, rules, review_state = triage(body)
        row = HealthRecordRow(
            record_id=f"hr_{uuid4().hex}",
            elder_id=actor.elder_id,
            thread_id=body.thread_id,
            source_event_id=source,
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
            if source:
                await lock_source(session, source)
                existing = await session.scalar(
                    select(HealthRecordRow).where(HealthRecordRow.source_event_id == source)
                )
                if existing is not None:
                    owner = await session.scalar(
                        select(ConversationThread.thread_id).where(
                            ConversationThread.thread_id == existing.thread_id,
                            ConversationThread.device_id == actor.device_id,
                            ConversationThread.elder_id == actor.elder_id,
                        )
                    )
                    if (
                        not owner
                        or (not active and existing.thread_id != body.thread_id)
                        or existing.elder_id != actor.elder_id
                    ):
                        raise ContractError(403, "FORBIDDEN", "健康记录归属不符。")
                    if any(
                        getattr(existing, key) != getattr(body, key)
                        for key in (
                            "systolic",
                            "diastolic",
                            "sleep_hours",
                            "mood",
                            "chief_complaint",
                        )
                    ):
                        raise ContractError(409, "STATE_CONFLICT", "同一事件内容不一致。")
                    order_id = await session.scalar(
                        select(WorkOrder.order_id).where(
                            WorkOrder.source_event_id == source,
                            WorkOrder.elder_id == actor.elder_id,
                        )
                    )
                    return _record_from_row(existing, order_id=order_id)
            if not active:
                raise ContractError(403, "FORBIDDEN", "当前会话无权写入该长者的健康记录。")
            if body.thread_id.startswith("health-"):
                # Consume only our dedicated thread, atomically with the record and alert.
                consumed = await session.scalar(
                    update(ConversationThread)
                    .where(
                        ConversationThread.thread_id == body.thread_id,
                        ConversationThread.device_id == actor.device_id,
                        ConversationThread.elder_id == actor.elder_id,
                        ConversationThread.ended_at.is_(None),
                    )
                    .values(ended_at=row.recorded_at)
                    .returning(ConversationThread.thread_id)
                )
                if consumed is None:
                    raise ContractError(403, "FORBIDDEN", "健康采集会话无效或已结束。")
            session.add(row)
            try:
                await session.flush()
            except IntegrityError as error:
                # uq_health_records_pending_thread：一个会话至多一个待处理事项。
                raise ContractError(
                    409, "STATE_CONFLICT", "该会话已有待处理的健康事项，请先完成复核。"
                ) from error
            order = None
            if row.review_state in PENDING:
                order = await self._create_alert_order(session, actor, row)
        return _record_from_row(row, order_id=order.order_id if order is not None else None)

    async def _create_alert_order(
        self, session: AsyncSession, actor: AuthContext, row: HealthRecordRow
    ) -> WorkOrder:
        """黄/红健康事项必须落到内部工单；同一记录只建一单，以记录号做业务事件号。"""
        if actor.room_id is None or self.building_of_room is None:
            raise ContractError(409, "STATE_CONFLICT", "当前设备没有房间绑定，无法创建健康工单。")
        building_id = await self.building_of_room(actor.room_id)
        if building_id is None:
            raise ContractError(409, "STATE_CONFLICT", "房间未绑定楼栋，无法创建健康工单。")
        if not actor.device_id:
            raise ContractError(403, "FORBIDDEN", "缺少设备。")
        source = row.source_event_id or _health_event_id(row.record_id)
        if not row.source_event_id:
            await lock_source(session, source)
        return await merge_order(
            session,
            row.elder_id,
            building_id,
            OrderIn(
                source_event_id=source,
                kind="health_alert",
                detail="健康采集：红色分级，等待医生复核，护工先到房间查看"
                if row.grade == "red"
                else "健康采集：黄色分级，等待护工复核",
            ),
            self.clock(),
            actor.device_id,
            actor.room_id,
            red=row.grade == "red",
        )

    async def pending_reviews(self, actor: AuthContext, page: Listing) -> Page[PendingHealthReview]:
        if actor.role != "staff":
            raise ContractError(403, "FORBIDDEN", "仅负责护工可查询。")
        h = HealthRecordRow
        conditions = (h.elder_id.in_(self.scope(actor)), h.review_state.in_(PENDING))
        query = (
            select(
                h.record_id,
                h.thread_id,
                h.elder_id,
                h.grade,
                h.review_state,
                h.recorded_at,
                WorkOrder.order_id,
            )
            .outerjoin(
                WorkOrder,
                (WorkOrder.elder_id == h.elder_id)
                & (
                    WorkOrder.source_event_id
                    == func.coalesce(h.source_event_id, literal("health_") + h.record_id)
                ),
            )
            .where(*conditions)
            .order_by(h.recorded_at, h.record_id)
        )
        async with self.sessions() as session:
            total = await session.scalar(select(func.count()).select_from(h).where(*conditions))
            rows = await session.execute(query.limit(page.limit).offset(page.offset))
            return Page[PendingHealthReview](
                items=[PendingHealthReview.model_validate(r) for r in rows.mappings()],
                total=total or 0,
                limit=page.limit,
                offset=page.offset,
            )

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
            record_ids = [row.record_id for row in rows]
            orders: dict[str, str] = {}
            receipts: dict[str, str] = {}
            if record_ids:
                order_rows = (
                    await session.execute(
                        select(WorkOrder.source_event_id, WorkOrder.order_id).where(
                            WorkOrder.elder_id == elder_id,
                            WorkOrder.source_event_id.in_(
                                [r.source_event_id or _health_event_id(r.record_id) for r in rows]
                            ),
                        )
                    )
                ).all()
                orders = {
                    source_event_id: order_id
                    for source_event_id, order_id in order_rows
                    if source_event_id is not None
                }
                receipt_rows = (
                    (
                        await session.execute(
                            select(CareIdempotencyReceipt).where(
                                CareIdempotencyReceipt.operation == HOSPITAL_OPERATION,
                                CareIdempotencyReceipt.actor_id == HOSPITAL_ACTOR,
                                CareIdempotencyReceipt.idempotency_key == HOSPITAL_KEY,
                                CareIdempotencyReceipt.target_id.in_(record_ids),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                receipts = {
                    row.target_id: str(row.response["receipt_ref"])
                    for row in receipt_rows
                    if row.target_id is not None and row.response.get("state") == "sent"
                }
        return Page[HealthRecord](
            items=[
                _record_from_row(
                    row,
                    order_id=orders.get(row.source_event_id or _health_event_id(row.record_id)),
                    hospital_receipt=receipts.get(row.record_id),
                )
                for row in rows
            ],
            total=total or 0,
            limit=filters.limit,
            offset=filters.offset,
        )

    async def review(self, actor: AuthContext, body: HealthReview, key: str) -> HealthRecord:
        if actor.role not in ("staff", "doctor"):
            raise ContractError(403, "FORBIDDEN", "当前身份无权复核健康事项。")
        scope = ReceiptScope("review_health", body.thread_id, actor.actor_id, key)
        async with self.sessions.begin() as session:
            replay = await self._replay(session, actor, body, scope)
            if replay is not None:
                return replay

            row = await session.scalar(
                select(HealthRecordRow)
                .where(
                    HealthRecordRow.thread_id == body.thread_id,
                    HealthRecordRow.review_state.in_(PENDING),
                )
                .with_for_update()
            )
            if row is None:
                # 并发提交时先完成的事务已办结：同键重放仍要取回原成功结果。
                replay = await self._replay(session, actor, body, scope)
                if replay is not None:
                    return replay
                raise ContractError(409, "STATE_CONFLICT", "该会话没有待处理的健康事项。")
            if not await self._authorized(session, actor, row.elder_id):
                raise ContractError(403, "FORBIDDEN", "当前身份无权复核该长者的健康事项。")

            required = REVIEWER_ROLE.get(row.review_state)
            if actor.role != required:
                message = (
                    "黄色事项须由负责楼栋的护工先复核。"
                    if required == "staff"
                    else "红色或待医生事项只能由绑定医生复核。"
                )
                raise ContractError(403, "FORBIDDEN", message)

            hospital_receipt = None
            if actor.role == "doctor" and row.grade == "red" and body.decision == "confirm":
                hospital_receipt = await self._request_hospital(session, row, body.note)

            if body.decision != "follow_up":
                row.review_state = REVIEW_STATES[body.decision]
            order_id = await session.scalar(
                select(WorkOrder.order_id).where(
                    WorkOrder.elder_id == row.elder_id,
                    WorkOrder.source_event_id
                    == (row.source_event_id or _health_event_id(row.record_id)),
                )
            )
            result = _record_from_row(row, order_id=order_id, hospital_receipt=hospital_receipt)
            result = _review_response(actor, result)
            scope.save(session, body, result)
            return result

    async def _replay(
        self,
        session: AsyncSession,
        actor: AuthContext,
        body: HealthReview,
        scope: ReceiptScope,
    ) -> HealthRecord | None:
        """同键重放：先按当前关系校验资源授权，再回放原结果；内容不同按冲突处理。"""
        receipt = await scope.get(session)
        if receipt is None:
            return None
        result = HealthRecord.model_validate(receipt.response["result"])
        if not await self._authorized(session, actor, result.elder_id):
            raise ContractError(403, "FORBIDDEN", "当前身份无权复核该长者的健康事项。")
        if receipt.response.get("request") != body.model_dump(mode="json", exclude_unset=True):
            raise ContractError(409, "IDEMPOTENCY_CONFLICT", "同一去重编号对应的操作内容不一致。")
        return _review_response(actor, result)

    async def _authorized(self, session: AsyncSession, actor: AuthContext, elder_id: str) -> bool:
        authorized = await session.scalar(
            select(literal(elder_id)).where(literal(elder_id).in_(self.scope(actor)))
        )
        return authorized is not None

    async def _request_hospital(
        self, session: AsyncSession, row: HealthRecordRow, note: str
    ) -> str:
        """按记录号稳定去重：同一事项最多一次模拟请求，重复确认取回原回执。"""
        existing = await session.scalar(
            select(CareIdempotencyReceipt).where(
                CareIdempotencyReceipt.operation == HOSPITAL_OPERATION,
                CareIdempotencyReceipt.target_id == row.record_id,
                CareIdempotencyReceipt.actor_id == HOSPITAL_ACTOR,
                CareIdempotencyReceipt.idempotency_key == HOSPITAL_KEY,
            )
        )
        if existing is not None:
            if existing.response.get("state") == "sent":
                return str(existing.response["receipt_ref"])
            raise ContractError(
                502, "HOSPITAL_UNKNOWN", "上次模拟医院请求结果未知，请人工核对后再处理。"
            )

        # 先独立提交“请求中”占位：进程重启后同一记录不会被再次外呼。
        async with self.sessions.begin() as reservation:
            reservation.add(
                CareIdempotencyReceipt(
                    receipt_id=uuid4().hex,
                    operation=HOSPITAL_OPERATION,
                    target_id=row.record_id,
                    actor_id=HOSPITAL_ACTOR,
                    idempotency_key=HOSPITAL_KEY,
                    request_hash=sha256(f"{row.record_id}:{note}".encode()).hexdigest(),
                    response={"state": "requesting"},
                )
            )
            try:
                await reservation.flush()
            except IntegrityError as error:
                raise ContractError(
                    409, "STATE_CONFLICT", "该事项的模拟医院请求正在处理中。"
                ) from error

        hospital = self.hospital if self.hospital is not None else SimulatedHospital()
        try:
            receipt_ref = await hospital.submit(
                elder_id=row.elder_id, record_id=row.record_id, note=note
            )
        except Exception as error:
            # 模拟实现只在确定未送达时抛错；真实适配器需自行区分“结果未知”。
            async with self.sessions.begin() as cleanup:
                reserved = await cleanup.scalar(
                    select(CareIdempotencyReceipt).where(
                        CareIdempotencyReceipt.operation == HOSPITAL_OPERATION,
                        CareIdempotencyReceipt.target_id == row.record_id,
                        CareIdempotencyReceipt.actor_id == HOSPITAL_ACTOR,
                        CareIdempotencyReceipt.idempotency_key == HOSPITAL_KEY,
                    )
                )
                if reserved is not None:
                    await cleanup.delete(reserved)
            raise ContractError(
                502, "HOSPITAL_UNAVAILABLE", "模拟医院请求未送达，请稍后重试。"
            ) from error

        async with self.sessions.begin() as marked:
            reserved = await marked.scalar(
                select(CareIdempotencyReceipt).where(
                    CareIdempotencyReceipt.operation == HOSPITAL_OPERATION,
                    CareIdempotencyReceipt.target_id == row.record_id,
                    CareIdempotencyReceipt.actor_id == HOSPITAL_ACTOR,
                    CareIdempotencyReceipt.idempotency_key == HOSPITAL_KEY,
                )
            )
            if reserved is not None:
                reserved.response = {"state": "sent", "receipt_ref": receipt_ref}
        return receipt_ref


def _health_event_id(record_id: str) -> str:
    """健康记录对应的业务事件号：工单按它去重，同一记录只建一单。"""
    return f"health_{record_id}"
