"""对话域 MCP 工单调用端：同进程 MCP、超时/重试、错误映射与审计。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from time import perf_counter
from uuid import uuid4

from mcp.client import Client
from pydantic import ValidationError

from companion.contracts.ports import AuthContext
from companion.dialogue.tools import ToolError, WorkOrderReceipt, WorkOrderRequest
from companion.mcp.audit import McpAuditSink, NullMcpAuditSink
from companion.mcp.care_server import CareWorkOrderBusiness, build_care_server
from companion.mcp.handoff import McpFailureSink, NullMcpFailureSink
from companion.mcp.models import (
    CARE_TOOL_NAME,
    MCP_ALLOWED_KINDS,
    CareWorkOrderResult,
    McpCallAudit,
    McpFailureEvent,
    McpToolConfig,
    ToolContext,
)

LOG = logging.getLogger(__name__)

# 只有依赖/超时可以前台重试；权限、状态冲突、参数错误一律不重试。
_RETRYABLE = frozenset({"DEPENDENCY_UNAVAILABLE"})
# 前台重试耗尽后移交给 Care 持久化恢复的最终错误；4xx 不移交。
_HANDOFF_CODES = frozenset({"DEPENDENCY_UNAVAILABLE"})


@dataclass(frozen=True)
class McpCareWorkOrderTool:
    """实现对话域 WorkOrderTool，把每次建单转换成一次同进程 MCP 工具调用。"""

    business: CareWorkOrderBusiness
    config: McpToolConfig = field(default_factory=McpToolConfig)
    audit: McpAuditSink = field(default_factory=NullMcpAuditSink)
    failure_sink: McpFailureSink = field(default_factory=NullMcpFailureSink)

    async def create(
        self, request: WorkOrderRequest, auth_context: AuthContext
    ) -> WorkOrderReceipt:
        self._validate(request, auth_context)
        started = perf_counter()
        attempts = 0
        for attempt in range(self.config.max_retries + 1):
            attempts = attempt + 1
            call_id = f"mcp_{uuid4().hex}"
            try:
                result = await self._call_once(request, auth_context)
            except TimeoutError:
                error = ToolError("DEPENDENCY_UNAVAILABLE", "工单服务超时，请稍后再试。")
            except ToolError as failure:
                error = failure
            except Exception:
                error = ToolError("DEPENDENCY_UNAVAILABLE", "工单服务暂时不可用。")
            else:
                if result.ok and result.order_id is not None and result.status is not None:
                    self._record(call_id, request, result, attempts, started)
                    return WorkOrderReceipt(order_id=result.order_id, status=result.status)
                if result.ok:
                    error = ToolError("DEPENDENCY_UNAVAILABLE", "工单服务返回了不完整的回执。")
                else:
                    error = ToolError(
                        result.code or "DEPENDENCY_UNAVAILABLE",
                        result.message or "工单服务暂时不可用。",
                    )

            if error.code not in _RETRYABLE or attempt >= self.config.max_retries:
                self._record(
                    call_id,
                    request,
                    CareWorkOrderResult(ok=False, code=error.code, message=error.message),
                    attempts,
                    started,
                )
                await self._handoff(call_id, request, error, attempts, started, auth_context)
                raise error
        raise AssertionError("unreachable")

    async def _call_once(
        self, request: WorkOrderRequest, auth_context: AuthContext
    ) -> CareWorkOrderResult:
        server = build_care_server(
            self.business,
            ToolContext(actor=auth_context, source_event_id=request.source_event_id),
        )
        async with asyncio.timeout(self.config.timeout_ms / 1000):
            async with Client(server) as client:
                result = await client.call_tool(
                    CARE_TOOL_NAME,
                    {"kind": request.kind, "detail": request.detail},
                )
        if getattr(result, "is_error", False):
            raise ToolError("DEPENDENCY_UNAVAILABLE", "工单服务暂时不可用。")
        content = getattr(result, "content", None) or []
        text = getattr(content[0], "text", None) if content else None
        if not isinstance(text, str):
            raise ToolError("DEPENDENCY_UNAVAILABLE", "工单服务返回了无法识别的结果。")
        try:
            return CareWorkOrderResult.model_validate_json(text)
        except ValidationError:
            raise ToolError("DEPENDENCY_UNAVAILABLE", "工单服务返回了无法识别的结果。") from None

    @staticmethod
    def _validate(request: WorkOrderRequest, auth_context: AuthContext) -> None:
        if (
            auth_context.role != "device"
            or auth_context.identity_mode != "verified"
            or auth_context.elder_id is None
        ):
            raise ToolError("FORBIDDEN", "请先确认长者身份后再建单。")
        if request.kind not in MCP_ALLOWED_KINDS:
            raise ToolError("FORBIDDEN", "设备仅可提交求助与安全事项。")
        if request.source_event_id.startswith("sos-") or not request.source_event_id.startswith(
            "sess_"
        ):
            raise ToolError("FORBIDDEN", "MCP 工单只接受可信语音定稿事件。")

    async def _handoff(
        self,
        call_id: str,
        request: WorkOrderRequest,
        error: ToolError,
        attempts: int,
        started: float,
        actor: AuthContext,
    ) -> None:
        """仅超时/依赖故障移交；移交失败不能掩盖原 UX-08 错误。"""
        if error.code not in _HANDOFF_CODES:
            return
        event = McpFailureEvent(
            turn_id=request.source_event_id,
            kind=request.kind,
            mcp_call_id=call_id,
            code=error.code,
            elapsed_ms=round((perf_counter() - started) * 1000),
            retries=attempts - 1,
        )
        try:
            # The text is only for same-process turn verification. Keep it
            # off the serializable failure event and all logging sinks.
            receive = getattr(self.failure_sink, "handoff_verified", None)
            if receive is None:
                await self.failure_sink.handoff(event)
            else:
                async with asyncio.timeout(self.config.timeout_ms / 1000):
                    await receive(event, actor, request.detail)
        except Exception as failure:
            LOG.warning("mcp failure handoff failed: %s", type(failure).__name__)

    def _record(
        self,
        call_id: str,
        request: WorkOrderRequest,
        result: CareWorkOrderResult,
        attempts: int,
        started: float,
    ) -> None:
        self.audit.record(
            McpCallAudit(
                call_id=call_id,
                tool=CARE_TOOL_NAME,
                turn_id=request.source_event_id,
                order_id=result.order_id,
                status=result.status,
                code=result.code,
                elapsed_ms=round((perf_counter() - started) * 1000, 3),
                attempts=attempts,
            )
        )
