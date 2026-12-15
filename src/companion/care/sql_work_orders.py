"""PostgreSQL work-order reads, claims, and idempotency receipts."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import get_args
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import Select, func, select, true
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from companion.care.api import Claim, Close, Kind, Order, OrderIn, OrderList, WorkState
from companion.care.reminders import BUSINESS_TIMEZONE
from companion.care.sql_receipts import ReceiptScope
from companion.care.work_orders import ClaimReceipt, CloseReceipt
from companion.contracts.models import Page
from companion.contracts.ports import AuthContext
from companion.domain.models import WorkOrder
from companion.platform.http import ContractError, unavailable


def order_from_row(row: WorkOrder) -> Order:
    return Order.model_validate(
        {
            "order_id": row.order_id,
            "elder_id": row.elder_id,
            "device_id": row.device_id,
            "room_id": row.room_id,
            "kind": row.type,
            "status": row.status,
            "source_event_id": row.source_event_id,
            "building_id": row.building_id,
            "detail": row.detail,
            "created_at": row.created_at,
            "assignee_id": row.assignee_id,
            "closed_at": row.closed_at,
            "resolution": row.resolution,
            "version": row.version,
        }
    )


@dataclass(frozen=True)
class PostgresWorkOrderRepository:
    sessions: async_sessionmaker[AsyncSession]

    async def list_orders(
        self,
        actor: AuthContext,
        scope: Select[str | None],
        filters: OrderList,
    ) -> Page[Order]:
        query = _scoped_orders(actor, scope)
        if filters.status is not None:
            query = query.where(WorkOrder.status == filters.status)
        if filters.kind is not None:
            query = query.where(WorkOrder.type == filters.kind)
        if filters.date_from is not None and filters.date_from != date.min:
            first = datetime.combine(filters.date_from, time.min, BUSINESS_TIMEZONE)
            query = query.where(WorkOrder.created_at >= first)
        if filters.date_to is not None and filters.date_to != date.max:
            end = datetime.combine(filters.date_to + timedelta(days=1), time.min, BUSINESS_TIMEZONE)
            query = query.where(WorkOrder.created_at < end)

        # A single statement keeps the count and page on the same authorization snapshot.
        rows = query.cte("authorized_orders")
        totals = select(func.count().label("total")).select_from(rows).subquery()
        page = (
            select(rows)
            .order_by(rows.c.created_at.desc(), rows.c.order_id)
            .limit(filters.limit)
            .offset(filters.offset)
            .subquery()
        )
        paged_order = aliased(WorkOrder, page)
        statement = (
            select(paged_order, totals.c.total)
            .select_from(totals)
            .outerjoin(page, true())
            .order_by(page.c.created_at.desc(), page.c.order_id)
        )
        async with self.sessions() as session:
            result = (await session.execute(statement)).all()
            return Page[Order](
                items=[order_from_row(row) for row, _ in result if row is not None],
                total=result[0][1] if result else 0,
                limit=filters.limit,
                offset=filters.offset,
            )

    async def get_order(
        self,
        actor: AuthContext,
        scope: Select[str | None],
        order_id: str,
    ) -> Order:
        async with self.sessions() as session:
            row = await session.scalar(
                _scoped_orders(actor, scope).where(WorkOrder.order_id == order_id),
            )
            if row is None:
                raise ContractError(403, "FORBIDDEN", "当前身份无权查看此工单。")
            return order_from_row(row)

    @asynccontextmanager
    async def claim_transaction(self, order_id: str) -> AsyncIterator["WorkOrderClaimTransaction"]:
        async with self.sessions.begin() as session:
            row = await session.get(WorkOrder, order_id, with_for_update=True)
            yield WorkOrderClaimTransaction(session, order_id, row)

    @asynccontextmanager
    async def close_transaction(self, order_id: str) -> AsyncIterator["WorkOrderCloseTransaction"]:
        async with self.sessions.begin() as session:
            row = await session.get(WorkOrder, order_id, with_for_update=True)
            yield WorkOrderCloseTransaction(session, order_id, row)

    async def create_order(
        self,
        elder_id: str | None,
        building_id: str,
        body: OrderIn,
        created_at: datetime,
        device_id: str,
        room_id: str,
    ) -> Order:
        async with self.sessions.begin() as session:
            await lock_source(session, body.source_event_id)
            row = await merge_order(
                session, elder_id, building_id, body, created_at, device_id, room_id
            )
            return order_from_row(row)


async def lock_source(session: AsyncSession, source: str) -> None:
    # Serialize first inserts as well as upgrades. A row lock alone cannot lock an absent row.
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtext(source))))


async def merge_order(
    session: AsyncSession,
    elder_id: str | None,
    building_id: str,
    body: OrderIn,
    created_at: datetime,
    device_id: str,
    room_id: str,
    *,
    red: bool = False,
) -> WorkOrder:
    """Caller owns the source lock. Row lock also serializes claim and close."""
    if not device_id or not room_id:
        raise ContractError(403, "FORBIDDEN", "求助缺少设备或房间。")
    row = await session.scalar(
        select(WorkOrder).where(WorkOrder.source_event_id == body.source_event_id).with_for_update()
    )
    if row is None:
        row = WorkOrder(
            order_id=f"wo_{uuid4().hex}",
            elder_id=elder_id,
            device_id=device_id,
            room_id=room_id,
            building_id=building_id,
            source_event_id=body.source_event_id,
            type=body.kind,
            status="open",
            detail=body.detail,
            created_at=created_at,
            version=1,
        )
        session.add(row)
        await session.flush()
        return row
    if (row.elder_id, row.building_id, row.device_id, row.room_id) != (
        elder_id,
        building_id,
        device_id,
        room_id,
    ):
        raise ContractError(403, "FORBIDDEN", "来源事件不属于当前设备与长者。")
    upgrade = (red and row.type in ("help_request", "sensitive_event")) or (
        row.type == "help_request" and body.kind in ("sensitive_event", "health_alert")
    )
    if upgrade:
        row.type = body.kind
        # 升级只保留结构化摘要，不能把历史原文重新拼回工单详情。
        row.detail = f"{body.detail}；原事项已合并"[:1000]
        row.version += 1
        if row.status == "closed":
            # The original close receipt retains the assignee, time and resolution.
            row.status = "open"
            row.assignee_id = None
            row.closed_at = None
            row.resolution = None
        await session.flush()
    return row


@dataclass
class WorkOrderClaimTransaction:
    session: AsyncSession
    order_id: str
    row: WorkOrder | None

    async def get_order(self) -> Order | None:
        if self.row is None:
            return None
        try:
            return order_from_row(self.row)
        except ValidationError:
            # Unmapped legacy rows have no complete Care contract or trusted routing metadata.
            return None

    async def get_claim_receipt(self, actor_id: str, key: str) -> ClaimReceipt | None:
        scope = ReceiptScope("claim_work_order", self.order_id, actor_id, key)
        receipt = await scope.get(self.session)
        if receipt is None:
            return None
        request = Claim.model_validate(receipt.response["request"])
        return ClaimReceipt(
            request.expected_version, Order.model_validate(receipt.response["result"])
        )

    async def claim_open(self, expected_version: int, actor_id: str) -> Order | None:
        if self.row is None or self.row.status != "open" or self.row.version != expected_version:
            return None
        self.row.status = "in_progress"
        self.row.assignee_id = actor_id
        self.row.version += 1
        return order_from_row(self.row)

    async def save_claim_receipt(self, actor_id: str, key: str, receipt: ClaimReceipt) -> None:
        ReceiptScope("claim_work_order", self.order_id, actor_id, key).save(
            self.session,
            Claim(expected_version=receipt.expected_version),
            receipt.order,
        )


WorkOrderScope = Callable[[AuthContext], Select[str | None]]


def _scoped_orders(
    actor: AuthContext,
    scope: Select[str | None],
) -> Select[WorkOrder]:
    order = select(WorkOrder).where(
        WorkOrder.building_id.is_not(None),
        WorkOrder.source_event_id.is_not(None),
        WorkOrder.detail.is_not(None),
        WorkOrder.type.in_(get_args(Kind)),
        WorkOrder.status.in_(get_args(WorkState)),
    )
    if actor.role == "staff":
        return order.where(WorkOrder.building_id.in_(scope))
    if actor.role == "doctor":
        return order.where(WorkOrder.elder_id.in_(scope))
    raise ContractError(403, "FORBIDDEN", "当前身份无权查看此工单。")


@dataclass(frozen=True)
class SqlWorkOrderReads:
    repository: PostgresWorkOrderRepository
    scope: WorkOrderScope

    async def execute(
        self,
        operation: str,
        actor: AuthContext,
        arguments: dict[str, object],
    ) -> object:
        if operation == "list_work_orders":
            filters = arguments["filters"]
            assert isinstance(filters, OrderList)
            return await self.repository.list_orders(actor, self.scope(actor), filters)
        if operation == "get_work_order":
            order_id = arguments["order_id"]
            assert isinstance(order_id, str)
            return await self.repository.get_order(actor, self.scope(actor), order_id)
        raise unavailable()


@dataclass
class WorkOrderCloseTransaction:
    session: AsyncSession
    order_id: str
    row: WorkOrder | None

    async def get_order(self) -> Order | None:
        if self.row is None:
            return None
        try:
            return order_from_row(self.row)
        except ValidationError:
            # Unmapped legacy rows have no complete Care contract or trusted routing metadata.
            return None

    async def get_close_receipt(self, actor_id: str, key: str) -> CloseReceipt | None:
        scope = ReceiptScope("close_work_order", self.order_id, actor_id, key)
        receipt = await scope.get(self.session)
        if receipt is None:
            return None
        request = Close.model_validate(receipt.response["request"])
        return CloseReceipt(
            request.expected_version,
            request.resolution,
            Order.model_validate(receipt.response["result"]),
        )

    async def close_order(
        self,
        expected_version: int,
        actor_id: str,
        resolution: str,
        closed_at: datetime,
    ) -> Order | None:
        if (
            self.row is None
            or self.row.status != "in_progress"
            or self.row.assignee_id != actor_id
            or self.row.version != expected_version
        ):
            return None
        self.row.status = "closed"
        self.row.closed_at = closed_at
        self.row.resolution = resolution
        self.row.version += 1
        return order_from_row(self.row)

    async def save_close_receipt(self, actor_id: str, key: str, receipt: CloseReceipt) -> None:
        ReceiptScope("close_work_order", self.order_id, actor_id, key).save(
            self.session,
            Close(expected_version=receipt.expected_version, resolution=receipt.resolution),
            receipt.order,
        )
