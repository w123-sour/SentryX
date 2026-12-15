"""Care 工单工具真实接入：只经 CarePort.execute 直调，不碰 care 表。

E10-D 口径：``source_event_id`` 由对话/语音事件上下文生成（定稿 ``turn_id``），
Care 负责关联、去重、并发控制与严重度升级；本层只做参数转换和错误映射。
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException
from pydantic import ValidationError

from companion.care.api import Order, OrderIn
from companion.contracts.ports import AuthContext, DomainPort
from companion.dialogue.tools import ToolError, WorkOrderReceipt, WorkOrderRequest
from companion.platform.http import ContractError


@dataclass(frozen=True)
class CareWorkOrderTool:
    """对话域到 Care 工单端口的直调适配器；身份只认运行时 AuthContext。"""

    port: DomainPort

    async def create(
        self, request: WorkOrderRequest, auth_context: AuthContext
    ) -> WorkOrderReceipt:
        try:
            result = await self.port.execute(
                "create_work_order",
                auth_context,
                {
                    "body": OrderIn(
                        source_event_id=request.source_event_id,
                        kind=request.kind,
                        detail=request.detail,
                    )
                },
            )
        except ContractError as error:
            raise ToolError(error.code, str(error.detail)) from None
        except HTTPException as error:
            # 端口未注册/依赖不可用时 unavailable() 抛的是无 code 的 503。
            raise ToolError("DEPENDENCY_UNAVAILABLE", str(error.detail)) from None

        if isinstance(result, Order):
            order = result
        else:
            try:
                # 演示形态的内存 Care 端口返回同合同 dict，按 Order 校验后再取回执。
                order = Order.model_validate(result)
            except ValidationError:
                raise ToolError(
                    "DEPENDENCY_UNAVAILABLE", "工单服务返回了无法识别的结果。"
                ) from None
        return WorkOrderReceipt(order_id=order.order_id, status=order.status)
