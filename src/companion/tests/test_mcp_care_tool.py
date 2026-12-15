"""同进程 MCP 工单工具：schema、可信上下文、超时/重试、错误映射与装配。"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from mcp.client import Client

from companion.care.api import Order, OrderIn
from companion.config import Settings
from companion.contracts.ports import AuthContext
from companion.dialogue.api import DialogueIn, DialogueOut
from companion.dialogue.defaults import build_dialogue_port
from companion.dialogue.tools import ToolError, WorkOrderRequest
from companion.mcp.audit import InMemoryMcpAuditSink
from companion.mcp.care_server import PortCareWorkOrderBusiness, build_care_server
from companion.mcp.client import McpCareWorkOrderTool
from companion.mcp.handoff import InMemoryMcpFailureSink
from companion.mcp.models import CARE_TOOL_NAME, McpToolConfig, ToolContext
from companion.platform.http import ContractError
from companion.system_one.mock import MockClassifier

VERIFIED = AuthContext(
    actor_id="pad_mcp_01",
    role="device",
    device_id="pad_mcp_01",
    room_id="room_a",
    elder_id="elder_mcp_a",
    binding_version=1,
    identity_mode="verified",
)
GENERIC = AuthContext(
    actor_id="pad_mcp_02",
    role="device",
    device_id="pad_mcp_02",
    room_id="room_b",
    identity_mode="generic",
)


def _order(source_event_id: str = "sess_mcp-1") -> Order:
    return Order(
        order_id="wo_mcp_1",
        elder_id="elder_mcp_a",
        building_id="building_a",
        source_event_id=source_event_id,
        kind="help_request",
        detail="快来帮我",
        status="open",
        created_at=datetime.now(UTC),
        version=1,
    )


class FakeBusiness:
    def __init__(
        self,
        *,
        order: Order | None = None,
        error: Exception | None = None,
        delay: float = 0.0,
        fail_first: Exception | None = None,
    ) -> None:
        self.calls: list[tuple[OrderIn, AuthContext]] = []
        self.orders: dict[str, Order] = {}
        self._order = order
        self._error = error
        self._delay = delay
        self._fail_first = fail_first

    async def __call__(self, body: OrderIn, actor: AuthContext) -> Order:
        self.calls.append((body, actor))
        if self._delay:
            await asyncio.sleep(self._delay)
        if self._fail_first is not None:
            error, self._fail_first = self._fail_first, None
            raise error
        if self._error is not None:
            raise self._error
        existing = self.orders.get(body.source_event_id)
        if existing is not None:
            return existing
        order = self._order or _order(body.source_event_id)
        self.orders[body.source_event_id] = order
        return order


class RecordingCarePort:
    def __init__(self) -> None:
        self.calls: list[tuple[str, AuthContext, dict[str, object]]] = []

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        self.calls.append((operation, actor, arguments))
        body = arguments["body"]
        assert isinstance(body, OrderIn)
        return Order(
            order_id="wo_wired_1",
            elder_id=actor.elder_id,
            building_id="building_a",
            source_event_id=body.source_event_id,
            kind=body.kind,
            detail=body.detail,
            status="open",
            created_at=datetime.now(UTC),
            version=1,
        )


def _request(
    *,
    kind: str = "help_request",
    source_event_id: str = "sess_mcp-1",
    detail: str = "快来帮我",
) -> WorkOrderRequest:
    return WorkOrderRequest(kind=kind, source_event_id=source_event_id, detail=detail)


async def test_server_schema_exposes_only_kind_and_detail() -> None:
    server = build_care_server(FakeBusiness(), ToolContext(VERIFIED, "sess_mcp-1"))
    async with Client(server) as client:
        tools = await client.list_tools()

    assert [tool.name for tool in tools.tools] == [CARE_TOOL_NAME]
    schema = tools.tools[0].input_schema
    assert set(schema["properties"]) == {"kind", "detail"}
    assert "source_event_id" not in schema["properties"]
    assert "elder_id" not in schema["properties"]


async def test_server_rejects_sos_source_even_if_called_directly() -> None:
    business = FakeBusiness()
    server = build_care_server(business, ToolContext(VERIFIED, "sos-call-1"))
    async with Client(server) as client:
        result = await client.call_tool(
            CARE_TOOL_NAME, {"kind": "help_request", "detail": "快来帮我"}
        )

    content = getattr(result, "content", None) or []
    text = getattr(content[0], "text", None) if content else None
    assert isinstance(text, str)
    payload = json.loads(text)
    assert payload["ok"] is False
    assert payload["code"] == "FORBIDDEN"
    assert business.calls == []


async def test_tool_binds_trusted_context_and_records_audit() -> None:
    business = FakeBusiness()
    audit = InMemoryMcpAuditSink()
    tool = McpCareWorkOrderTool(
        business=business,
        config=McpToolConfig(timeout_ms=1000, max_retries=0),
        audit=audit,
    )

    receipt = await tool.create(_request(), VERIFIED)

    assert receipt.order_id == "wo_mcp_1"
    assert receipt.status == "open"
    body, actor = business.calls[0]
    assert body.source_event_id == "sess_mcp-1"
    assert body.kind == "help_request"
    assert actor is VERIFIED
    assert audit.records[0].order_id == "wo_mcp_1"
    assert audit.records[0].turn_id == "sess_mcp-1"
    assert audit.records[0].attempts == 1


@pytest.mark.parametrize(
    ("work_request", "actor"),
    (
        (_request(source_event_id="sos-call-1"), VERIFIED),
        (_request(source_event_id="turn-typed-1"), VERIFIED),
        (_request(kind="missed_dose"), VERIFIED),
        (_request(), GENERIC),
    ),
)
async def test_tool_rejects_untrusted_sources_kinds_and_identities(
    work_request: WorkOrderRequest, actor: AuthContext
) -> None:
    business = FakeBusiness()
    tool = McpCareWorkOrderTool(business=business, config=McpToolConfig(max_retries=0))

    with pytest.raises(ToolError) as failure:
        await tool.create(work_request, actor)

    assert failure.value.code == "FORBIDDEN"
    assert business.calls == []


async def test_contract_error_is_mapped_without_retry() -> None:
    business = FakeBusiness(error=ContractError(409, "STATE_CONFLICT", "工单状态已变化。"))
    audit = InMemoryMcpAuditSink()
    tool = McpCareWorkOrderTool(
        business=business,
        config=McpToolConfig(timeout_ms=1000, max_retries=1),
        audit=audit,
    )

    with pytest.raises(ToolError) as failure:
        await tool.create(_request(), VERIFIED)

    assert failure.value.code == "STATE_CONFLICT"
    assert len(business.calls) == 1
    assert audit.records[0].code == "STATE_CONFLICT"
    assert audit.records[0].attempts == 1


async def test_timeout_retries_once_with_same_source_event() -> None:
    business = FakeBusiness(delay=0.2)
    audit = InMemoryMcpAuditSink()
    tool = McpCareWorkOrderTool(
        business=business,
        config=McpToolConfig(timeout_ms=50, max_retries=1),
        audit=audit,
    )

    with pytest.raises(ToolError) as failure:
        await tool.create(_request(), VERIFIED)

    assert failure.value.code == "DEPENDENCY_UNAVAILABLE"
    assert len(business.calls) == 2
    assert {body.source_event_id for body, _ in business.calls} == {"sess_mcp-1"}
    assert audit.records[0].attempts == 2


async def test_dependency_error_retries_and_succeeds() -> None:
    business = FakeBusiness(
        fail_first=ContractError(503, "DEPENDENCY_UNAVAILABLE", "工单服务暂时不可用。")
    )
    audit = InMemoryMcpAuditSink()
    tool = McpCareWorkOrderTool(
        business=business,
        config=McpToolConfig(timeout_ms=1000, max_retries=1),
        audit=audit,
    )

    receipt = await tool.create(_request(), VERIFIED)

    assert receipt.order_id == "wo_mcp_1"
    assert len(business.calls) == 2
    assert audit.records[0].order_id == "wo_mcp_1"
    assert audit.records[0].attempts == 2


async def test_unexpected_error_maps_to_dependency_unavailable() -> None:
    business = FakeBusiness(error=RuntimeError("boom"))
    tool = McpCareWorkOrderTool(
        business=business,
        config=McpToolConfig(timeout_ms=1000, max_retries=0),
    )

    with pytest.raises(ToolError) as failure:
        await tool.create(_request(), VERIFIED)

    assert failure.value.code == "DEPENDENCY_UNAVAILABLE"
    assert len(business.calls) == 1


async def test_failure_handoff_after_timeout_retries_exhausted() -> None:
    business = FakeBusiness(delay=0.2)
    sink = InMemoryMcpFailureSink()
    tool = McpCareWorkOrderTool(
        business=business,
        config=McpToolConfig(timeout_ms=50, max_retries=1),
        failure_sink=sink,
    )

    with pytest.raises(ToolError) as failure:
        await tool.create(_request(), VERIFIED)

    assert failure.value.code == "DEPENDENCY_UNAVAILABLE"
    assert len(sink.events) == 1
    event = sink.events[0]
    assert event.turn_id == "sess_mcp-1"
    assert event.kind == "help_request"
    assert event.code == "DEPENDENCY_UNAVAILABLE"
    assert event.retries == 1
    assert event.mcp_call_id.startswith("mcp_")
    assert event.elapsed_ms >= 0


@pytest.mark.parametrize(
    ("status", "code"),
    ((403, "FORBIDDEN"), (409, "STATE_CONFLICT"), (422, "VALIDATION_ERROR")),
)
async def test_failure_handoff_skips_non_retryable_errors(status: int, code: str) -> None:
    business = FakeBusiness(error=ContractError(status, code, "不可重试。"))
    sink = InMemoryMcpFailureSink()
    tool = McpCareWorkOrderTool(
        business=business,
        config=McpToolConfig(timeout_ms=1000, max_retries=1),
        failure_sink=sink,
    )

    with pytest.raises(ToolError) as failure:
        await tool.create(_request(), VERIFIED)

    assert failure.value.code == code
    assert sink.events == []


@pytest.mark.parametrize("field", ["order_id", "status"])
async def test_invalid_port_receipt_retries_then_hands_off(field: str) -> None:
    result = _order().model_dump()
    if field == "order_id":
        del result[field]
    else:
        result[field] = "invalid"
    port = AsyncMock()
    port.execute.return_value = result
    sink = InMemoryMcpFailureSink()
    tool = McpCareWorkOrderTool(PortCareWorkOrderBusiness(port), failure_sink=sink)

    with pytest.raises(ToolError) as failure:
        await tool.create(_request(), VERIFIED)

    assert failure.value.code == "DEPENDENCY_UNAVAILABLE"
    assert port.execute.await_count == 2
    assert [event.retries for event in sink.events] == [1]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "UNAUTHENTICATED"),
        (403, "FORBIDDEN"),
        (409, "STATE_CONFLICT"),
        (422, "VALIDATION_ERROR"),
        (429, "HTTP_ERROR"),
        (503, "DEPENDENCY_UNAVAILABLE"),
    ],
)
async def test_plain_http_error_retry_and_handoff(status: int, code: str) -> None:
    business = FakeBusiness(error=HTTPException(status, "内部详情"))
    sink = InMemoryMcpFailureSink()
    tool = McpCareWorkOrderTool(business, failure_sink=sink)

    with pytest.raises(ToolError) as failure:
        await tool.create(_request(), VERIFIED)

    assert failure.value.code == code
    assert "内部详情" not in failure.value.message
    assert len(business.calls) == (2 if status == 503 else 1)
    assert len(sink.events) == (1 if status == 503 else 0)


async def test_failure_handoff_skips_success() -> None:
    sink = InMemoryMcpFailureSink()
    tool = McpCareWorkOrderTool(
        business=FakeBusiness(),
        config=McpToolConfig(timeout_ms=1000, max_retries=0),
        failure_sink=sink,
    )

    receipt = await tool.create(_request(), VERIFIED)

    assert receipt.order_id == "wo_mcp_1"
    assert sink.events == []


async def test_failure_handoff_for_dependency_unavailable() -> None:
    business = FakeBusiness(
        error=ContractError(503, "DEPENDENCY_UNAVAILABLE", "工单服务暂时不可用。")
    )
    sink = InMemoryMcpFailureSink()
    tool = McpCareWorkOrderTool(
        business=business,
        config=McpToolConfig(timeout_ms=1000, max_retries=0),
        failure_sink=sink,
    )

    with pytest.raises(ToolError) as failure:
        await tool.create(_request(), VERIFIED)

    assert failure.value.code == "DEPENDENCY_UNAVAILABLE"
    assert len(sink.events) == 1
    assert sink.events[0].retries == 0


async def test_failure_handoff_sink_error_does_not_mask_tool_error() -> None:
    class FailingSink:
        async def handoff(self, event: object) -> None:
            raise RuntimeError("sink down")

    tool = McpCareWorkOrderTool(
        business=FakeBusiness(error=RuntimeError("boom")),
        config=McpToolConfig(timeout_ms=1000, max_retries=0),
        failure_sink=FailingSink(),
    )

    with pytest.raises(ToolError) as failure:
        await tool.create(_request(), VERIFIED)

    assert failure.value.code == "DEPENDENCY_UNAVAILABLE"


async def test_same_source_replays_return_original_order() -> None:
    business = FakeBusiness()
    tool = McpCareWorkOrderTool(
        business=business,
        config=McpToolConfig(timeout_ms=1000, max_retries=0),
    )

    first = await tool.create(_request(), VERIFIED)
    second = await tool.create(_request(), VERIFIED)

    assert first == second
    assert len(business.calls) == 2
    assert len(business.orders) == 1


async def test_build_dialogue_port_uses_mcp_when_enabled() -> None:
    care = RecordingCarePort()
    port = build_dialogue_port(
        classifier=MockClassifier(),
        care=care,
        settings=Settings(
            s2_provider="",
            mcp_tool_enabled=True,
            mcp_tool_timeout_ms=1000,
            mcp_tool_max_retries=0,
        ),
    )

    outcome = await port.execute(
        "create_dialogue",
        VERIFIED,
        {
            "body": DialogueIn(
                request_id="req_mcp_wired",
                thread_id="thread_mcp_wired",
                turn_id="sess_mcp-1",
                text="快来帮我",
            )
        },
    )

    assert isinstance(outcome, DialogueOut)
    assert outcome.route == "handoff"
    operation, actor, arguments = care.calls[0]
    assert operation == "create_work_order"
    assert actor is VERIFIED
    body = arguments["body"]
    assert isinstance(body, OrderIn)
    assert body.source_event_id == "sess_mcp-1"
