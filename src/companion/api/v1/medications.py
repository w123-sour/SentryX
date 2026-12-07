"""用药计划查询与口头确认。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from companion.api.deps import get_his, get_runtime_context, require_scope
from companion.infra.adapters.base import HisAdapter
from companion.schemas.common import ApiResponse
from companion.schemas.medication import MedicationConfirmRequest, MedicationPlanResponse
from companion.security.auth import TokenPayload
from companion.security.guards import (
    RuntimeContext,
    assert_elder_access,
    assert_thread_access,
    tool_elder_id,
)
from companion.security.rbac import Action

router = APIRouter(prefix="/elders", tags=["medications"])


@router.get("/{elder_id}/medications", response_model=ApiResponse[list[MedicationPlanResponse]])
async def list_medications(
    elder_id: str,
    ctx: RuntimeContext = Depends(get_runtime_context),
    _: TokenPayload = Depends(require_scope(Action.VIEW_HEALTH)),
) -> ApiResponse[list[MedicationPlanResponse]]:
    assert_elder_access(ctx, elder_id)
    # 骨架返回示例计划；真实实现从 medication_plans 表按 elder_id 查
    return ApiResponse(
        data=[
            MedicationPlanResponse(
                plan_id="plan-demo-001",
                elder_id=elder_id,
                drug_name="示例药",
                dose="1 片",
                schedule={"times": ["08:00", "20:00"]},
            )
        ]
    )


@router.post("/{elder_id}/medications/{plan_id}/confirm", response_model=ApiResponse[dict])
async def confirm_medication(
    elder_id: str,
    plan_id: str,
    payload: MedicationConfirmRequest,
    ctx: RuntimeContext = Depends(get_runtime_context),
    his: HisAdapter = Depends(get_his),
    _: TokenPayload = Depends(require_scope(Action.VIEW_HEALTH)),
) -> ApiResponse[dict]:
    assert_elder_access(ctx, elder_id)
    if payload.thread_id:
        assert_thread_access(ctx, payload.thread_id)
    # 闸门三：工单里的 elder_id 只从 runtime 取，忽略路径参数里的值
    trusted_elder_id = tool_elder_id(ctx, elder_id)

    order_id = None
    if not payload.confirmed:
        order_id = his.create_work_order(
            elder_id=trusted_elder_id,
            order_type="missed_medication",
            detail=f"用药计划 {plan_id} 未确认，请前往提醒",
        )
    return ApiResponse(
        data={
            "plan_id": plan_id,
            "confirmed": payload.confirmed,
            "work_order_id": order_id,
        }
    )
