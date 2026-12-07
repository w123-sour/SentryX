"""三种身份的 token 签发端点。骨架阶段 subject/elder_ids 由请求体接收，
真实部署时应由运营后台/设备绑定/HIS 校验后再签发。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from companion.api.deps import get_token_manager
from companion.config import Settings, get_settings
from companion.schemas.common import ApiResponse
from companion.schemas.identity import TokenIssueRequest, TokenIssueResponse
from companion.security.auth import IdentityType, TokenManager
from companion.security.rbac import scopes_for

router = APIRouter(prefix="/auth", tags=["auth"])


def _ttl(settings: Settings, identity_type: IdentityType) -> int:
    return {
        IdentityType.DEVICE: settings.device_token_ttl_seconds,
        IdentityType.STAFF: settings.staff_token_ttl_seconds,
        IdentityType.FAMILY: settings.family_token_ttl_seconds,
    }[identity_type]


def _issue(
    body: TokenIssueRequest,
    identity_type: IdentityType,
    manager: TokenManager,
    settings: Settings,
) -> ApiResponse[TokenIssueResponse]:
    scopes = body.scopes or sorted(scopes_for(identity_type))
    ttl = body.ttl_seconds or _ttl(settings, identity_type)
    token = manager.issue(
        identity_type,
        body.subject,
        scopes,
        ttl_seconds=ttl,
        elder_ids=body.elder_ids,
    )
    return ApiResponse(
        data=TokenIssueResponse(
            access_token=token,
            token_type="bearer",
            expires_in=ttl,
        )
    )


@router.post("/device", response_model=ApiResponse[TokenIssueResponse])
async def issue_device_token(
    body: TokenIssueRequest,
    manager: TokenManager = Depends(get_token_manager),
    settings: Settings = Depends(get_settings),
) -> ApiResponse[TokenIssueResponse]:
    return _issue(body, IdentityType.DEVICE, manager, settings)


@router.post("/staff", response_model=ApiResponse[TokenIssueResponse])
async def issue_staff_token(
    body: TokenIssueRequest,
    manager: TokenManager = Depends(get_token_manager),
    settings: Settings = Depends(get_settings),
) -> ApiResponse[TokenIssueResponse]:
    # B 方案：护工必须按排班携带负责的长者，服务端自动生成 elder:<id> scope，
    # 不接受调用方手写通配授权，避免一个 token 打开全院长者的访问面。
    if not body.elder_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="护工 token 必须携带 elder_ids（按排班授权负责的长者）",
        )
    base_scopes = body.scopes or sorted(scopes_for(IdentityType.STAFF))
    scopes = sorted(set(base_scopes) | {f"elder:{eid}" for eid in body.elder_ids})
    return _issue(
        body.model_copy(update={"scopes": scopes}),
        IdentityType.STAFF,
        manager,
        settings,
    )


@router.post("/family", response_model=ApiResponse[TokenIssueResponse])
async def issue_family_token(
    body: TokenIssueRequest,
    manager: TokenManager = Depends(get_token_manager),
    settings: Settings = Depends(get_settings),
) -> ApiResponse[TokenIssueResponse]:
    return _issue(body, IdentityType.FAMILY, manager, settings)
