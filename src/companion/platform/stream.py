"""公开流式端点 JWT 工具。

成员 5 钉板 a/b/d/e：
- a. 路径 GET /stream/{media_id}?token={jwt}（不跟 services 域
   /api/v1/media/{id}/playback 撞车）
- b. token 只证身份不授内容权——每次请求必重查 check_playable
   （status=published + license_ref 有效）
- d. token 签发/校验直调——platform 域自实现，不依赖 services 域
- e. 素材可读直调——platform 域端点自己调 DomainPort 查

签发给前端的 token payload：
{
    "media_id": "media_opera_01",      # 绑定的素材
    "device_id": "pad_demo_01",        # 绑定的设备
    "session_id": "pbs_media_opera_01",# 播放会话
    "exp": 1744262400                  # 10 分钟过期
}
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import jwt
from fastapi import HTTPException

from companion.config import Settings


def issue_stream_token(
    media_id: str,
    device_id: str,
    session_id: str,
    settings: Settings,
) -> str:
    """签发短寿命 JWT（成员 5 钉板 d）。"""
    now = datetime.now(UTC)
    payload = {
        "media_id": media_id,
        "device_id": device_id,
        "session_id": session_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=settings.stream_jwt_ttl_seconds)).timestamp()),
        "iss": "companion-platform",
        "aud": "stream",
    }
    return jwt.encode(payload, settings.stream_jwt_secret, algorithm=settings.jwt_algorithm)


def verify_stream_token(token: str, settings: Settings) -> dict:
    """校验短寿命 JWT；过期/签名错/缺失必要字段 → HTTPException(401)。"""
    try:
        payload = jwt.decode(
            token,
            settings.stream_jwt_secret,
            algorithms=[settings.jwt_algorithm],
            audience="stream",
            issuer="companion-platform",
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(401, "STREAM_TOKEN_EXPIRED") from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(401, f"STREAM_TOKEN_INVALID: {exc}") from exc

    # 必要字段校验
    for field in ("media_id", "device_id", "session_id"):
        if not payload.get(field):
            raise HTTPException(401, f"STREAM_TOKEN_MISSING_FIELD: {field}")

    return payload
