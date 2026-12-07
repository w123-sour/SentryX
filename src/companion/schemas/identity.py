"""身份与 token 请求响应。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from companion.security.auth import IdentityType


class TokenIssueRequest(BaseModel):
    """签发请求。真实场景 subject 与 elder_ids 由后台绑定校验，骨架阶段从请求体接收。"""

    identity_type: IdentityType
    subject: str = Field(min_length=1)
    scopes: list[str] = Field(default_factory=list)
    elder_ids: list[str] = Field(default_factory=list)
    ttl_seconds: int | None = Field(default=None, gt=0)


class TokenIssueResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
