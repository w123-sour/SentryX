"""MCP 工具合同：可信调用上下文、工单回执与审计记录。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from companion.contracts.models import Contract, Id, Text
from companion.contracts.ports import AuthContext

CARE_SERVER_NAME = "care"
CARE_TOOL_NAME = "create_work_order"
# MCP 只开放设备侧求助与安全事项；漏服、健康告警、身份核验不走该入口。
MCP_ALLOWED_KINDS = ("help_request", "sensitive_event")


@dataclass(frozen=True)
class ToolContext:
    """服务端绑定的调用上下文；不进入 MCP 参数 schema，模型不可见。"""

    actor: AuthContext
    source_event_id: str


class CareWorkOrderResult(Contract):
    """MCP 工具的结构化回执；失败也走同一 envelope，不依赖协议异常。"""

    ok: bool
    order_id: Id | None = None
    status: Literal["open", "in_progress", "closed"] | None = None
    code: str | None = None
    message: Text | None = None


@dataclass(frozen=True)
class McpCallAudit:
    """调用端审计：只记协议与业务编号，不记长者身份或求助原文。"""

    call_id: Id
    tool: str
    turn_id: str
    order_id: Id | None
    status: str | None
    code: str | None
    elapsed_ms: float
    attempts: int


@dataclass(frozen=True)
class McpFailureEvent:
    """前台重试耗尽后的移交事件；不含身份或原文。

    可信 AuthContext 与定稿事件证明由独立服务端上下文传递，不能仅凭 turn_id
    授权补写；第三阶段 Care 持久化接口再决定落库形态。
    """

    turn_id: str
    kind: str
    mcp_call_id: Id
    code: str
    elapsed_ms: int
    retries: int


@dataclass(frozen=True)
class McpToolConfig:
    timeout_ms: int = 2000
    max_retries: int = 1
