"""对话请求响应。"""

from __future__ import annotations

from pydantic import BaseModel, Field

from companion.system_one.base import Intent


class DialogueRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    thread_id: str | None = None
    device_id: str | None = None


class DialogueResponse(BaseModel):
    intent: Intent
    confidence: float
    is_sensitive: bool
    needs_escalation: bool
    privacy_constrained: bool
    latency_ms: float
    work_order_id: str | None = None
    reply: str
