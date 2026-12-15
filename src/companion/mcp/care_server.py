"""Care 工单 MCP server：同进程运行，只暴露 kind/detail，身份与来源由上下文绑定。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError
from starlette.exceptions import HTTPException

from companion.care.api import Order, OrderIn
from companion.contracts.ports import AuthContext, DomainPort
from companion.mcp.models import CARE_SERVER_NAME, CARE_TOOL_NAME, ToolContext
from companion.platform.http import ERROR_CODES, ContractError


class CareWorkOrderBusiness(Protocol):
    """Care 侧只需提供普通异步业务函数，不依赖 MCP SDK。"""

    async def __call__(self, body: OrderIn, actor: AuthContext) -> Order: ...


@dataclass(frozen=True)
class PortCareWorkOrderBusiness:
    """把现有 Care 域端口适配成普通业务函数；业务校验仍由 Care 负责。"""

    port: DomainPort

    async def __call__(self, body: OrderIn, actor: AuthContext) -> Order:
        result = await self.port.execute("create_work_order", actor, {"body": body})
        if isinstance(result, Order):
            return result
        # 演示形态的内存 Care 端口返回同合同 dict。
        try:
            return Order.model_validate(result)
        except ValidationError:
            # 请求已交给 Care，回执损坏时只能按原来源重试。
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "工单服务返回了无效回执。") from None


def _error(code: str, message: str) -> dict[str, object]:
    return {"ok": False, "code": code, "message": message}


def _context_denial(context: ToolContext) -> dict[str, object] | None:
    """服务端二次校验：即使绕过客户端，也不接受按键来源或未确认身份。"""
    if context.source_event_id.startswith("sos-") or not context.source_event_id.startswith(
        "sess_"
    ):
        return _error("FORBIDDEN", "MCP 工单只接受可信语音定稿事件。")
    actor = context.actor
    if actor.role != "device" or actor.identity_mode != "verified" or actor.elder_id is None:
        return _error("FORBIDDEN", "请先确认长者身份后再建单。")
    return None


def build_care_server(business: CareWorkOrderBusiness, context: ToolContext) -> MCPServer:
    """每次调用绑定一个可信上下文；MCP 参数里不出现身份、房间、来源事件号。"""

    server = MCPServer(CARE_SERVER_NAME)

    @server.tool(name=CARE_TOOL_NAME)
    async def create_work_order(
        kind: Literal["help_request", "sensitive_event"], detail: str
    ) -> dict[str, object]:
        denial = _context_denial(context)
        if denial is not None:
            return denial
        try:
            order = await business(
                OrderIn(
                    source_event_id=context.source_event_id,
                    kind=kind,
                    detail=detail,
                ),
                context.actor,
            )
        except ContractError as error:
            return _error(error.code, str(error.detail))
        except HTTPException as error:
            if 400 <= error.status_code < 500:
                return _error(ERROR_CODES.get(error.status_code, "HTTP_ERROR"), "工单请求被拒绝。")
            return _error("DEPENDENCY_UNAVAILABLE", "工单服务暂时不可用。")
        except ValidationError:
            return _error("VALIDATION_ERROR", "工单参数不合法。")
        return {"ok": True, "order_id": order.order_id, "status": order.status}

    return server
