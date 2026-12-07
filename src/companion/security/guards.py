"""三道隔离闸门（AGENTS.md 6.3）：会话 / 记忆 / 工具，必须写测试。"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import Select

from companion.domain.models import MemoryChunk
from companion.security.auth import IdentityType

logger = logging.getLogger(__name__)


class RuntimeContext(BaseModel):
    """身份确定后强制注入的运行上下文，模型与客户端都改不了。"""

    identity_type: IdentityType
    subject: str
    scopes: list[str] = Field(default_factory=list)
    elder_id: str = ""  # 设备/护工场景锁定；家属场景可为空
    allowed_elder_ids: list[str] = Field(default_factory=list)  # 家属可访问范围
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    source: str = "device_binding"
    privacy_constrained: bool = False  # 双人间/同房间另一人 → 收敛隐私


class GuardViolation(Exception):
    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        self.message = message
        super().__init__(message)


def assert_thread_access(ctx: RuntimeContext, thread_id: str) -> None:
    """闸门一·会话隔离：thread_id 必须属于当前 elder，伪造返回 403。"""
    prefix = f"{ctx.elder_id}:"
    if not ctx.elder_id or not thread_id.startswith(prefix):
        raise GuardViolation(403, "thread_id 不属于当前长者")


def assert_elder_access(ctx: RuntimeContext, elder_id: str) -> None:
    """身份隔离：设备/护工锁定本人，家属只能访问关联长者。"""
    if ctx.elder_id:
        if elder_id != ctx.elder_id:
            raise GuardViolation(403, "无权访问其他长者的档案")
        return
    if elder_id not in ctx.allowed_elder_ids:
        raise GuardViolation(403, "无权访问该长者的档案")


def scoped_memory_query(stmt: Select[Any], ctx: RuntimeContext) -> Select[Any]:
    """闸门二·记忆隔离：pgvector 查询强制带 WHERE elder_id = runtime.elder_id。"""
    if not ctx.elder_id:
        raise GuardViolation(403, "无有效 elder_id，禁止查询长期记忆")
    return stmt.where(MemoryChunk.elder_id == ctx.elder_id)


def tool_elder_id(ctx: RuntimeContext, proposed: str | None = None) -> str:
    """闸门三·工具授权：Tool 只认 runtime_context.elder_id，忽略模型/客户端传参。"""
    if proposed is not None and proposed != ctx.elder_id:
        logger.warning(
            "blocked elder_id override: proposed=%s runtime=%s subject=%s",
            proposed,
            ctx.elder_id,
            ctx.subject,
        )
    if not ctx.elder_id:
        raise GuardViolation(403, "无有效 elder_id，禁止调用长者工具")
    return ctx.elder_id
