"""长者档案：访问前先过身份闸门。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from companion.api.deps import get_runtime_context, require_scope
from companion.schemas.common import ApiResponse
from companion.security.auth import TokenPayload
from companion.security.guards import RuntimeContext, assert_elder_access
from companion.security.rbac import Action

router = APIRouter(prefix="/elders", tags=["elders"])


@router.get("/{elder_id}", response_model=ApiResponse[dict])
async def get_elder(
    elder_id: str,
    ctx: RuntimeContext = Depends(get_runtime_context),
    _: TokenPayload = Depends(require_scope(Action.VIEW_HEALTH)),
) -> ApiResponse[dict]:
    assert_elder_access(ctx, elder_id)
    # 骨架阶段返回脱敏占位；真实实现从 elders 表读取
    return ApiResponse(data={"elder_id": elder_id, "name": "（脱敏）", "status": "active"})
