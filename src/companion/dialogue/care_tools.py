"""Care 工单与用药读取的真实适配：只经 CarePort.execute 直调，不碰 care 表。

E10-D 口径：``source_event_id`` 由对话/语音事件上下文生成（定稿 ``turn_id``），
Care 负责关联、去重、并发控制与严重度升级；本层只做参数转换和错误映射。
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from fastapi import HTTPException
from pydantic import ValidationError

from companion.care.api import Order, OrderIn, Plan, PlanList
from companion.contracts.ports import AuthContext, DomainPort
from companion.dialogue.tools import ToolError, WorkOrderReceipt, WorkOrderRequest
from companion.platform.http import ContractError

# 口头播报只说药名和时间；标签里若带剂量数字，这里兜底剥掉（剂量让长者问护士）。
_DOSE_PATTERN = re.compile(r"\d+(?:\.\d+)?\s*(?:片|粒|毫克|毫升|ml|mg|g|克)", re.IGNORECASE)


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


@dataclass(frozen=True)
class CareMedicationReader:
    """读取本人当天在用用药计划；身份只认运行时 AuthContext 的 elder_id。

    剂量只留在库里：口头回复只给药名和时间，标签里的剂量数字在这里兜底剥掉。
    未锁定身份（elder_id 为空）直接 FORBIDDEN，绝不用设备/房间推断长者。
    """

    port: DomainPort
    today: Callable[[], date] | None = None

    async def list_active(self, auth_context: AuthContext) -> list[str]:
        elder_id = auth_context.elder_id
        if elder_id is None:
            raise ToolError("FORBIDDEN", "当前身份无法查看用药计划。")
        try:
            result = await self.port.execute(
                "list_plans",
                auth_context,
                {"elder_id": elder_id, "filters": PlanList(status="active")},
            )
        except ContractError as error:
            raise ToolError(error.code, str(error.detail)) from None
        except HTTPException:
            raise ToolError("DEPENDENCY_UNAVAILABLE", "用药服务暂时不可用。") from None

        current = (self.today or date.today)()
        plans = [plan for plan in _plans(result) if _covers(plan, current)]
        plans.sort(key=lambda plan: min(plan.schedule_times))
        return [_describe(plan) for plan in plans]


def _plans(result: object) -> list[Plan]:
    """兼容真库 Page[Plan] 与演示内存端口的同合同 dict，形状不符即依赖不可用。"""
    # dict 的 .items 是方法，必须先判类型再取字段，否则会把绑定方法当成分页数据。
    items = result.get("items") if isinstance(result, dict) else getattr(result, "items", None)
    if not isinstance(items, list):
        raise ToolError("DEPENDENCY_UNAVAILABLE", "用药服务返回了无法识别的结果。")
    plans: list[Plan] = []
    for item in items:
        if isinstance(item, Plan):
            plans.append(item)
            continue
        try:
            plans.append(Plan.model_validate(item))
        except ValidationError:
            raise ToolError("DEPENDENCY_UNAVAILABLE", "用药服务返回了无法识别的结果。") from None
    return plans


def _covers(plan: Plan, current: date) -> bool:
    """与调度器同一口径：只有今天落在计划起止区间内的才算在用。"""
    return plan.starts_on <= current and (plan.ends_on is None or plan.ends_on >= current)


def _describe(plan: Plan) -> str:
    label = _DOSE_PATTERN.sub("", plan.medication_label).strip(" \t，,、；;")
    return f"{label or '用药'}（{'、'.join(plan.schedule_times)}）"
