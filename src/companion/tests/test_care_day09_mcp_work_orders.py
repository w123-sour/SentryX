"""Day09 阶段二：MCP 工单业务接口的入参隔离、来源摘要与回执校验。"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from companion.care.api import Order, OrderIn
from companion.care.sql_port import VOICE_ORDER_DETAILS, voice_order
from companion.contracts.ports import AuthContext
from companion.dialogue.care_tools import CareWorkOrderTool
from companion.dialogue.tools import ToolError, WorkOrderRequest
from companion.platform.http import ContractError

VERIFIED = AuthContext(
    actor_id="pad_mcp_01",
    role="device",
    device_id="pad_mcp_01",
    room_id="room_mcp",
    elder_id="elder_mcp",
    binding_version=1,
    identity_mode="verified",
)
SECRET_TEXT = "快来帮我，我胸口疼，银行卡密码是 123456"


class RecordingCarePort:
    """记录适配器交给 Care 的参数；MCP 适配器不在本阶段实现。"""

    def __init__(self, result: object) -> None:
        self.calls: list[tuple[str, AuthContext, dict[str, object]]] = []
        self._result = result

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        self.calls.append((operation, actor, arguments))
        return self._result


def _order() -> Order:
    return Order(
        order_id="wo_mcp_1",
        elder_id="elder_mcp",
        building_id="building_mcp",
        source_event_id="sess_mcp-1",
        kind="help_request",
        detail="语音求助：长者请求护工到房间协助",
        status="open",
        created_at=datetime.now(UTC),
        version=1,
    )


@pytest.mark.parametrize("kind", ["help_request", "sensitive_event"])
def test_voice_order_replaces_final_text_with_structured_summary(kind: str) -> None:
    body = OrderIn(source_event_id="sess_mcp-1", kind=kind, detail=SECRET_TEXT)
    sanitized = voice_order(body)

    assert sanitized is not None
    # 来源与类型保持可信值，原文只用于核验，不进入仓储。
    assert sanitized.source_event_id == "sess_mcp-1"
    assert sanitized.kind == kind
    assert sanitized.detail == VOICE_ORDER_DETAILS[kind]
    assert SECRET_TEXT not in sanitized.detail


def test_voice_order_refuses_kinds_outside_device_allowlist() -> None:
    for kind in ("missed_dose", "health_alert", "identity_verify"):
        body = OrderIn(source_event_id="sess_mcp-1", kind=kind, detail="不可信内容")
        assert voice_order(body) is None


def test_order_contract_rejects_identity_and_routing_fields() -> None:
    with pytest.raises(ValidationError):
        OrderIn.model_validate(
            {
                "source_event_id": "sess_mcp-1",
                "kind": "help_request",
                "detail": "快来帮我",
                "elder_id": "elder_other",
                "device_id": "pad_other",
                "room_id": "room_other",
                "building_id": "building_other",
            }
        )
    # 模型可见参数只有来源、类型、详情；身份与楼栋由运行时授权上下文提供。
    assert set(OrderIn.model_fields) == {"source_event_id", "kind", "detail"}


async def test_adapter_keeps_trusted_turn_and_runtime_actor() -> None:
    care = RecordingCarePort(_order())
    receipt = await CareWorkOrderTool(care).create(
        WorkOrderRequest(kind="help_request", source_event_id="sess_mcp-1", detail=SECRET_TEXT),
        VERIFIED,
    )

    assert (receipt.order_id, receipt.status) == ("wo_mcp_1", "open")
    operation, actor, arguments = care.calls[0]
    body = arguments["body"]
    assert operation == "create_work_order" and actor is VERIFIED
    assert isinstance(body, OrderIn)
    # 原文此时仍保留给 Care 做定稿核验，由 Care 在核验通过后替换为摘要。
    assert body.source_event_id == "sess_mcp-1" and body.detail == SECRET_TEXT


@pytest.mark.parametrize(
    "result",
    [
        {},
        {"order_id": "wo_mcp_1", "status": "open"},
        {
            "order_id": "wo_mcp_1",
            "elder_id": "elder_mcp",
            "building_id": "building_mcp",
            "source_event_id": "sess_mcp-1",
            "kind": "help_request",
            "detail": "摘要",
            "status": "submitted",
            "created_at": datetime.now(UTC).isoformat(),
            "version": 1,
        },
    ],
)
async def test_receipt_without_id_or_valid_status_reports_failure(result: object) -> None:
    care = RecordingCarePort(result)
    with pytest.raises(ToolError) as failure:
        await CareWorkOrderTool(care).create(
            WorkOrderRequest(kind="help_request", source_event_id="sess_mcp-1", detail="快来帮我"),
            VERIFIED,
        )
    assert failure.value.code == "DEPENDENCY_UNAVAILABLE"


async def test_port_conflict_and_unavailable_keep_tool_codes() -> None:
    class FailingCarePort:
        def __init__(self, error: Exception) -> None:
            self._error = error

        async def execute(
            self, operation: str, actor: AuthContext, arguments: dict[str, object]
        ) -> object:
            raise self._error

    request = WorkOrderRequest(kind="help_request", source_event_id="sess_mcp-1", detail="快来帮我")
    for error, code in (
        (ContractError(409, "STATE_CONFLICT", "工单状态已变化。"), "STATE_CONFLICT"),
        (HTTPException(503, "该功能的服务尚未接入。"), "DEPENDENCY_UNAVAILABLE"),
    ):
        with pytest.raises(ToolError) as failure:
            await CareWorkOrderTool(FailingCarePort(error)).create(request, VERIFIED)
        assert failure.value.code == code
