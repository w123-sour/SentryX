"""护工工单创建。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from companion.api.deps import get_his, get_runtime_context, require_scope
from companion.infra.adapters.base import HisAdapter
from companion.schemas.common import ApiResponse
from companion.schemas.work_order import WorkOrderCreate
from companion.security.auth import TokenPayload
from companion.security.guards import RuntimeContext, assert_elder_access, tool_elder_id
from companion.security.rbac import Action

router = APIRouter(prefix="/work-orders", tags=["work_orders"])


@router.post("", response_model=ApiResponse[dict])
async def create_work_order(
    payload: WorkOrderCreate,
    ctx: RuntimeContext = Depends(get_runtime_context),
    his: HisAdapter = Depends(get_his),
    _: TokenPayload = Depends(require_scope(Action.CREATE_WORK_ORDER)),
) -> ApiResponse[dict]:
    assert_elder_access(ctx, payload.elder_id)
    # 高危副作用：真实部署走 LangGraph 子图 + HITL，不自动越级
    order_id = his.create_work_order(
        elder_id=tool_elder_id(ctx, payload.elder_id),
        order_type=payload.order_type,
        detail=payload.detail,
    )
    return ApiResponse(data={"order_id": order_id})
