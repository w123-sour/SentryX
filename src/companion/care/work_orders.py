"""Care work-order claims, closures, and their idempotent results."""

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from companion.care.api import Claim, Close, Order, OrderIn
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


@dataclass(frozen=True)
class CloseReceipt:
    expected_version: int
    resolution: str
    order: Order


class CloseTransaction(Protocol):
    async def get_order(self) -> Order | None: ...

    async def get_close_receipt(self, actor_id: str, key: str) -> CloseReceipt | None: ...

    async def close_order(
        self, expected_version: int, actor_id: str, resolution: str, closed_at: datetime
    ) -> Order | None:
        """Atomically close an order assigned to this actor at the expected version."""
        ...

    async def save_close_receipt(self, actor_id: str, key: str, receipt: CloseReceipt) -> None: ...


class CloseRepository(Protocol):
    def close_transaction(self, order_id: str) -> AbstractAsyncContextManager[CloseTransaction]:
        """Serialize closures for the order and commit the update and receipt together."""
        ...


@dataclass(frozen=True)
class WorkOrderClosePort:
    repository: CloseRepository
    authorize_building: Callable[[AuthContext, str], Awaitable[bool]]
    clock: Callable[[], datetime]

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        if operation != "close_work_order":
            raise unavailable()
        body = arguments["body"]
        order_id = arguments["order_id"]
        key = arguments["idempotency_key"]
        assert isinstance(body, Close)
        assert isinstance(order_id, str)
        assert isinstance(key, str)
        return await self.close(order_id, body, actor, key)

    async def close(self, order_id: str, body: Close, actor: AuthContext, key: str) -> Order:
        if actor.role != "staff":
            raise ContractError(403, "FORBIDDEN", "当前身份无权关闭工单。")

        async with self.repository.close_transaction(order_id) as transaction:
            order = await transaction.get_order()
            if order is None:
                raise ContractError(404, "NOT_FOUND", "工单不存在。")
            if not await self.authorize_building(actor, order.building_id):
                raise ContractError(403, "FORBIDDEN", "当前身份无权处理此楼栋工单。")

            previous = await transaction.get_close_receipt(actor.actor_id, key)
            if previous is not None:
                if (
                    previous.expected_version != body.expected_version
                    or previous.resolution != body.resolution
                ):
                    raise ContractError(
                        409, "IDEMPOTENCY_CONFLICT", "同一去重编号对应的操作内容不一致。"
                    )
                return previous.order

            if order.assignee_id != actor.actor_id:
                raise ContractError(409, "STATE_CONFLICT", "工单未被您认领，或已被他人认领。")
            closed = await transaction.close_order(
                body.expected_version, actor.actor_id, body.resolution, self.clock()
            )
            if closed is None:
                raise ContractError(409, "STATE_CONFLICT", "工单状态或版本已变化，请刷新后重试。")
            await transaction.save_close_receipt(
                actor.actor_id,
                key,
                CloseReceipt(body.expected_version, body.resolution, closed),
            )
            return closed


class CreateOrderRepository(Protocol):
    async def create_order(
        self,
        elder_id: str | None,
        building_id: str,
        body: OrderIn,
        created_at: datetime,
        device_id: str,
        room_id: str,
    ) -> Order:
        """Create the order once per source event and return the surviving row."""
        ...


@dataclass(frozen=True)
class WorkOrderCreatePort:
    """v1 只开放设备侧建单：身份未定只允许设备按键求助。

    楼栋来自会话绑定的房间，不是客户端入参，因此不再叠加护工的楼栋授权。
    """

    repository: CreateOrderRepository
    building_of_room: Callable[[str], Awaitable[str | None]]
    clock: Callable[[], datetime]

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        if operation != "create_work_order":
            raise unavailable()
        body = arguments["body"]
        assert isinstance(body, OrderIn)
        return await self.create(actor, body)

    async def create(self, actor: AuthContext, body: OrderIn) -> Order:
        if actor.role != "device":
            raise ContractError(403, "FORBIDDEN", "v1 仅支持设备侧建单。")
        if not actor.device_id or body.kind not in ("help_request", "sensitive_event"):
            raise ContractError(403, "FORBIDDEN", "设备仅可提交求助与安全事项。")
        if actor.elder_id is None:
            if body.kind != "help_request" or not body.source_event_id.startswith("sos-"):
                raise ContractError(403, "FORBIDDEN", "未确认身份仅允许按键求助。")
            body = body.model_copy(
                update={"detail": "设备按键求助，长者身份待确认，请前往房间查看。"}
            )
        if actor.room_id is None:
            raise ContractError(409, "STATE_CONFLICT", "当前设备未绑定房间，无法确定工单楼栋。")
        building_id = await self.building_of_room(actor.room_id)
        if building_id is None:
            raise ContractError(409, "STATE_CONFLICT", "房间未绑定楼栋，无法建单。")
        return await self.repository.create_order(
            actor.elder_id, building_id, body, self.clock(), actor.device_id, actor.room_id
        )
