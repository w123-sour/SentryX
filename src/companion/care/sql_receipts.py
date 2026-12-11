"""Transactional Care idempotency receipts shared by operation-specific repositories."""

from dataclasses import dataclass
from hashlib import sha256
from uuid import uuid4

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from companion.domain.models import CareIdempotencyReceipt


@dataclass(frozen=True)
class ReceiptScope:
    operation: str
    target_id: str | None
    actor_id: str
    key: str

    async def get(self, session: AsyncSession) -> CareIdempotencyReceipt | None:
        row = CareIdempotencyReceipt
        return await session.scalar(
            select(row).where(
                row.operation == self.operation,
                row.target_id == self.target_id,
                row.actor_id == self.actor_id,
                row.idempotency_key == self.key,
            )
        )

    def save(self, session: AsyncSession, request: BaseModel, result: BaseModel) -> None:
        request_json = request.model_dump_json(exclude_unset=True)
        session.add(
            CareIdempotencyReceipt(
                receipt_id=uuid4().hex,
                operation=self.operation,
                target_id=self.target_id,
                actor_id=self.actor_id,
                idempotency_key=self.key,
                request_hash=sha256(request_json.encode()).hexdigest(),
                response={
                    "request": request.model_dump(mode="json", exclude_unset=True),
                    "result": result.model_dump(mode="json", exclude_unset=True),
                },
            )
        )
