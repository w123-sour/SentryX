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

from datetime import UTC, date, datetime, timedelta

import jwt
from fastapi import HTTPException


def issue_stream_token(
    media_id: str,
    device_id: str,
    session_id: str,
    *,
    stream_jwt_secret: str,
    stream_jwt_ttl_seconds: int = 600,
    jwt_algorithm: str = "HS256",
) -> str:
    """签发短寿命 JWT（成员 5 钉板 d）。"""
    now = datetime.now(UTC)
    payload = {
        "media_id": media_id,
        "device_id": device_id,
        "session_id": session_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=stream_jwt_ttl_seconds)).timestamp()),
        "iss": "companion-platform",
        "aud": "stream",
    }
    return jwt.encode(payload, stream_jwt_secret, algorithm=jwt_algorithm)


def issue_report_audio_token(
    elder_id: str,
    business_date: date,
    binding_version: int | None = None,
    *,
    actor_id: str,
    stream_jwt_secret: str,
    stream_jwt_ttl_seconds: int = 600,
    jwt_algorithm: str = "HS256",
) -> str:
    """日报音频短寿命 token（口径1，机制六钉同 platform /stream）。

    token 只证身份不授内容权，端点每请求重查家属-长者绑定关系，
    解绑/过期即失效。
    签发/验签归位 platform：单一密钥事实源，services 只直调本函数。

    签名变更（2026-12-11 PR#97）：actor_id 改为 keyword-only 必填，
    强制调用方显式传 actor_id=家属actor_id，避免位置参数语义漂移。
    """
    now = datetime.now(UTC)
    payload = {
        "elder_id": elder_id,
        "business_date": business_date.isoformat(),
        "actor_id": actor_id,
        "binding_version": binding_version,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=stream_jwt_ttl_seconds)).timestamp()),
        "iss": "companion-platform",
        "aud": "report-audio",
    }
    return jwt.encode(payload, stream_jwt_secret, algorithm=jwt_algorithm)


def verify_stream_token(
    token: str,
    *,
    stream_jwt_secret: str,
    stream_jwt_ttl_seconds: int = 600,
    jwt_algorithm: str = "HS256",
) -> dict:
    """校验短寿命 JWT；过期/签名错/缺失必要字段 → HTTPException(401)。

    参数全拆出来（不依赖 Settings），方便 create_app 传入。
    """
    try:
        payload = jwt.decode(
            token,
            stream_jwt_secret,
            algorithms=[jwt_algorithm],
            audience="stream",
            issuer="companion-platform",
            options={"verify_exp": True},
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(401, "STREAM_TOKEN_EXPIRED") from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(401, f"STREAM_TOKEN_INVALID: {exc}") from exc

    for field in ("media_id", "device_id", "session_id"):
        if not payload.get(field):
            raise HTTPException(401, f"STREAM_TOKEN_MISSING_FIELD: {field}")

    return payload


def verify_report_audio_token(
    token: str,
    *,
    stream_jwt_secret: str,
    stream_jwt_ttl_seconds: int = 600,
    jwt_algorithm: str = "HS256",
) -> dict:
    """校验日报音频短寿命 JWT；过期/签名错/缺失必要字段 → HTTPException(401)。

    与 verify_stream_token 同密钥事实源，audience=report-audio。
    """
    try:
        payload = jwt.decode(
            token,
            stream_jwt_secret,
            algorithms=[jwt_algorithm],
            audience="report-audio",
            issuer="companion-platform",
            options={"verify_exp": True},
        )
    except jwt.ExpiredSignatureError as exc:
        raise HTTPException(401, "REPORT_AUDIO_TOKEN_EXPIRED") from exc
    except jwt.InvalidTokenError as exc:
        raise HTTPException(401, f"REPORT_AUDIO_TOKEN_INVALID: {exc}") from exc

    for field in ("elder_id", "business_date", "actor_id"):
        if not payload.get(field):
            raise HTTPException(401, f"REPORT_AUDIO_TOKEN_MISSING_FIELD: {field}")

    return payload
