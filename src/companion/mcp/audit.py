"""MCP 调用审计出口：默认只写脱敏字段，不落原始求助文本。"""

from __future__ import annotations

import logging
from typing import Protocol

from companion.mcp.models import McpCallAudit

LOG = logging.getLogger("companion.mcp.audit")


class McpAuditSink(Protocol):
    def record(self, audit: McpCallAudit) -> None: ...


class NullMcpAuditSink:
    def record(self, audit: McpCallAudit) -> None:
        return None


class InMemoryMcpAuditSink:
    """测试/评测用：保留完整审计记录供断言。"""

    def __init__(self) -> None:
        self.records: list[McpCallAudit] = []

    def record(self, audit: McpCallAudit) -> None:
        self.records.append(audit)


class LoggingMcpAuditSink:
    """生产默认：一行一条，只含调用编号、工具、turn、工单号、状态和耗时。"""

    def record(self, audit: McpCallAudit) -> None:
        LOG.info(
            "mcp call id=%s tool=%s turn=%s order=%s status=%s code=%s elapsed_ms=%.3f attempts=%d",
            audit.call_id,
            audit.tool,
            audit.turn_id,
            audit.order_id,
            audit.status,
            audit.code,
            audit.elapsed_ms,
            audit.attempts,
        )
