"""JWT 真实鉴权：设备 / 护工 / 家属三种身份各自签发与校验。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from enum import Enum

import jwt
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from companion.config import Settings


class IdentityType(str, Enum):
    DEVICE = "device"  # 长者端平板（单人间设备绑定 / 双人间声纹+确认）
    STAFF = "staff"  # 护工刷工牌临时 token
    FAMILY = "family"  # 异地子女 H5 登录


class TokenPayload(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    subject: str = Field(alias="sub")  # 主体：device_id / staff_id / family_user_id
    typ: IdentityType
    scopes: list[str] = Field(default_factory=list)
    elder_ids: list[str] = Field(default_factory=list)  # 家属只能访问关联长者
    iat: int
    exp: int

    @property
    def is_staff(self) -> bool:
        return self.typ is IdentityType.STAFF

    @property
    def is_family(self) -> bool:
        return self.typ is IdentityType.FAMILY


class TokenManager:
    """集中签发/校验 token。密钥与 TTL 全部来自 Settings，业务代码不接触。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def issue(
        self,
        identity_type: IdentityType,
        subject: str,
        scopes: list[str],
        *,
        ttl_seconds: int | None = None,
        elder_ids: list[str] | None = None,
    ) -> str:
        now = datetime.now(tz=UTC)
        ttl = ttl_seconds if ttl_seconds is not None else self._ttl_for(identity_type)
        payload = {
            "sub": subject,
            "typ": identity_type.value,
            "scopes": scopes,
            "elder_ids": elder_ids or [],
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(seconds=ttl)).timestamp()),
        }
        return jwt.encode(
            payload,
            self._settings.secret_key,
            algorithm=self._settings.jwt_algorithm,
        )

    def decode(self, token: str) -> TokenPayload:
        raw = jwt.decode(
            token,
            self._settings.secret_key,
            algorithms=[self._settings.jwt_algorithm],
        )
        try:
            return TokenPayload.model_validate(raw)
        except ValidationError as exc:
            # 签名合法但缺 claim / claim 类型错：属于无效 token，不能让 500 漏出去
            raise InvalidTokenError(f"token claim 不合法: {exc.error_count()} 处错误") from exc

    def _ttl_for(self, identity_type: IdentityType) -> int:
        return {
            IdentityType.DEVICE: self._settings.device_token_ttl_seconds,
            IdentityType.STAFF: self._settings.staff_token_ttl_seconds,
            IdentityType.FAMILY: self._settings.family_token_ttl_seconds,
        }[identity_type]


class InvalidTokenError(Exception):
    """token 解析或签名校验失败。"""
