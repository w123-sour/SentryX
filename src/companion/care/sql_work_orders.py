"""PostgreSQL row locking and receipts for Care work-order claims."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import Claim, Order
from companion.care.sql_receipts import ReceiptScope
from companion.care.work_orders import ClaimReceipt
from companion.domain.models import WorkOrder


def order_from_row(row: WorkOrder) -> Order:
    return Order.model_validate(
        {
            "order_id": row.order_id,
            "elder_id": row.elder_id,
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

    @asynccontextmanager
    async def claim_transaction(self, order_id: str) -> AsyncIterator["WorkOrderClaimTransaction"]:
        async with self.sessions.begin() as session:
            row = await session.get(WorkOrder, order_id, with_for_update=True)
            yield WorkOrderClaimTransaction(session, order_id, row)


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
