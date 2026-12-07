"""依赖注入集中点：从 app.state 取实例，解析 token，构造不可伪造的 RuntimeContext。"""

from __future__ import annotations

from collections.abc import Callable

import jwt
from fastapi import Depends, Header, HTTPException, Request

from companion.config import Settings, get_settings
from companion.infra.adapters.base import (
    AsrAdapter,
    HisAdapter,
    MediaAdapter,
    NotificationAdapter,
    TtsAdapter,
)
from companion.security.auth import (
    IdentityType,
    InvalidTokenError,
    TokenManager,
    TokenPayload,
)
from companion.security.guards import GuardViolation, RuntimeContext
from companion.security.rbac import Action, PermissionRepository, has_permission
from companion.system_one.base import SystemOneClassifier


def get_token_manager(request: Request) -> TokenManager:
    return request.app.state.token_manager


def get_permission_repository(request: Request) -> PermissionRepository:
    return request.app.state.permission_repo


def get_classifier(request: Request) -> SystemOneClassifier:
    return request.app.state.classifier


def get_notification(request: Request) -> NotificationAdapter:
    return request.app.state.notification


def get_asr(request: Request) -> AsrAdapter:
    return request.app.state.asr


def get_tts(request: Request) -> TtsAdapter:
    return request.app.state.tts


def get_his(request: Request) -> HisAdapter:
    return request.app.state.his


def get_media(request: Request) -> MediaAdapter:
    return request.app.state.media


async def get_current_identity(
    authorization: str | None = Header(default=None),
    manager: TokenManager = Depends(get_token_manager),
) -> TokenPayload:
    """ Bearer token 解析；签名/过期/claim 缺失统一 401。"""
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="缺少 Bearer token")
    try:
        return manager.decode(authorization.removeprefix("Bearer ").strip())
    except (jwt.PyJWTError, InvalidTokenError) as exc:
        raise HTTPException(status_code=401, detail="token 无效或已过期") from exc


def require_scope(*actions: Action) -> Callable[..., object]:
    """RBAC 依赖工厂：token scopes 与角色白名单同时满足才放行。"""

    async def dependency(identity: TokenPayload = Depends(get_current_identity)) -> TokenPayload:
        for action in actions:
            if not has_permission(identity, action):
                raise HTTPException(status_code=403, detail=f"缺少权限：{action.value}")
        return identity

    return dependency


async def get_runtime_context(
    request: Request,
    identity: TokenPayload = Depends(get_current_identity),
) -> RuntimeContext:
    """身份锚点落地：elder_id 只从签名 token / 后台绑定读取，不接受请求体传参。"""
    try:
        if identity.typ is IdentityType.DEVICE:
            # 设备 token 里的 elder_ids 由运营后台绑定后签发，客户端改不了
            return RuntimeContext(
                identity_type=identity.typ,
                subject=identity.subject,
                scopes=identity.scopes,
                elder_id=identity.elder_ids[0] if identity.elder_ids else "",
                confidence=1.0,
                source="device_binding",
                privacy_constrained=request.headers.get("x-privacy-constrained") == "true",
            )

        if identity.typ is IdentityType.STAFF:
            elder_id = request.headers.get("x-elder-id", "")
            if elder_id and not (
                f"elder:{elder_id}" in identity.scopes or "elder:*" in identity.scopes
            ):
                raise HTTPException(status_code=403, detail="护工 token 未授权该长者")
            return RuntimeContext(
                identity_type=identity.typ,
                subject=identity.subject,
                scopes=identity.scopes,
                elder_id=elder_id,
                confidence=1.0,
                source="staff_token",
            )

        # 家属：不带个人记忆进对话，只凭 allowed_elder_ids 读日报摘要
        return RuntimeContext(
            identity_type=identity.typ,
            subject=identity.subject,
            scopes=identity.scopes,
            elder_id="",
            allowed_elder_ids=identity.elder_ids,
            source="family_login",
        )
    except GuardViolation as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc


__all__ = [
    "Settings",
    "get_asr",
    "get_classifier",
    "get_current_identity",
    "get_his",
    "get_media",
    "get_notification",
    "get_permission_repository",
    "get_runtime_context",
    "get_settings",
    "get_token_manager",
    "get_tts",
    "require_scope",
]
