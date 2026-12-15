"""失败事件移交：前台重试耗尽且属依赖/超时时交给 Care 持久化恢复（第三阶段）。

事件只带关联与审计字段；可信 AuthContext 与定稿事件证明由独立服务端上下文传递，
不能仅凭 turn_id 授权补写。
"""

from __future__ import annotations

import logging
from typing import Protocol

from companion.mcp.models import McpFailureEvent

LOG = logging.getLogger("companion.mcp.handoff")


class McpFailureSink(Protocol):
    async def handoff(self, event: McpFailureEvent) -> None: ...


class NullMcpFailureSink:
    async def handoff(self, event: McpFailureEvent) -> None:
        return None


class InMemoryMcpFailureSink:
    """测试/评测用：保留移交事件供断言。"""

    def __init__(self) -> None:
        self.events: list[McpFailureEvent] = []

    async def handoff(self, event: McpFailureEvent) -> None:
        self.events.append(event)


class LoggingMcpFailureSink:
    """第三阶段前的默认落点：只记关联与审计字段，不记身份或原文。"""

    async def handoff(self, event: McpFailureEvent) -> None:
        LOG.warning(
            "mcp failure handoff turn=%s kind=%s call=%s code=%s elapsed_ms=%d retries=%d",
            event.turn_id,
            event.kind,
            event.mcp_call_id,
            event.code,
            event.elapsed_ms,
            event.retries,
        )
