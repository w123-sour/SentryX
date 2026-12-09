"""Care work-order claims and their idempotent results."""

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol

from companion.care.api import Claim, Order
from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError, unavailable


@dataclass(frozen=True)
class ClaimReceipt:
    expected_version: int
    order: Order


class ClaimTransaction(Protocol):
    async def get_order(self) -> Order | None: ...

    async def get_claim_receipt(self, actor_id: str, key: str) -> ClaimReceipt | None: ...

    async def claim_open(self, expected_version: int, actor_id: str) -> Order | None:
        """Atomically claim only an open order of this version and increment its version."""
        ...

    async def save_claim_receipt(self, actor_id: str, key: str, receipt: ClaimReceipt) -> None: ...


class ClaimRepository(Protocol):
    def claim_transaction(self, order_id: str) -> AbstractAsyncContextManager[ClaimTransaction]:
        """Serialize claims for the order and commit the update and receipt together."""
        ...


@dataclass(frozen=True)
class WorkOrderClaimPort:
    repository: ClaimRepository
    authorize_building: Callable[[AuthContext, str], Awaitable[bool]]

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        if operation != "claim_work_order":
            raise unavailable()
        body = arguments["body"]
        order_id = arguments["order_id"]
        key = arguments["idempotency_key"]
        assert isinstance(body, Claim)
        assert isinstance(order_id, str)
        assert isinstance(key, str)
        return await self.claim(order_id, body, actor, key)

    async def claim(self, order_id: str, body: Claim, actor: AuthContext, key: str) -> Order:
        if actor.role != "staff":
            raise ContractError(403, "FORBIDDEN", "当前身份无权认领工单。")

        async with self.repository.claim_transaction(order_id) as transaction:
            order = await transaction.get_order()
            if order is None:
                raise ContractError(404, "NOT_FOUND", "工单不存在。")
            if not await self.authorize_building(actor, order.building_id):
                raise ContractError(403, "FORBIDDEN", "当前身份无权认领此楼栋工单。")

            previous = await transaction.get_claim_receipt(actor.actor_id, key)
            if previous is not None:
                if previous.expected_version != body.expected_version:
                    raise ContractError(
                        409, "IDEMPOTENCY_CONFLICT", "同一去重编号对应的操作内容不一致。"
                    )
                return previous.order

            claimed = await transaction.claim_open(body.expected_version, actor.actor_id)
            if claimed is None:
                raise ContractError(409, "STATE_CONFLICT", "工单状态或版本已变化，请刷新后重试。")
            await transaction.save_claim_receipt(
                actor.actor_id, key, ClaimReceipt(body.expected_version, claimed)
            )
            return claimed
