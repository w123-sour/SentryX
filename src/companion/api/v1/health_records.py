"""健康采集结构化落档与查询。"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends

from companion.api.deps import get_runtime_context, require_scope
from companion.schemas.common import ApiResponse
from companion.schemas.health import HealthRecordCreate, HealthRecordResponse
from companion.security.auth import TokenPayload
from companion.security.guards import RuntimeContext, assert_elder_access, tool_elder_id
from companion.security.rbac import Action

router = APIRouter(tags=["health"])


@router.post("/health-records", response_model=ApiResponse[HealthRecordResponse])
async def create_health_record(
    payload: HealthRecordCreate,
    ctx: RuntimeContext = Depends(get_runtime_context),
    _: TokenPayload = Depends(require_scope(Action.VIEW_HEALTH)),
) -> ApiResponse[HealthRecordResponse]:
    elder_id = tool_elder_id(ctx)
    # 骨架返回落档结果；真实实现写入 health_records 表并触发异常阈值告警
    return ApiResponse(
        data=HealthRecordResponse(
            record_id="record-demo-001",
            elder_id=elder_id,
            recorded_at=datetime.now(tz=UTC),
            **payload.model_dump(),
        )
    )


@router.get(
    "/elders/{elder_id}/health-records",
    response_model=ApiResponse[list[HealthRecordResponse]],
)
async def list_health_records(
    elder_id: str,
    ctx: RuntimeContext = Depends(get_runtime_context),
    _: TokenPayload = Depends(require_scope(Action.VIEW_HEALTH)),
) -> ApiResponse[list[HealthRecordResponse]]:
    assert_elder_access(ctx, elder_id)
    return ApiResponse(data=[])
