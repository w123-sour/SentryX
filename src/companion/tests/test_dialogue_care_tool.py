"""对话域 Care 工单工具接入：参数转换、错误映射与装配优先级。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import cast

import pytest
from fastapi import HTTPException

from companion.care.api import Order, OrderIn
from companion.config import Settings
from companion.contracts.ports import AuthContext
from companion.dialogue.api import DialogueIn, DialogueOut
from companion.dialogue.care_tools import CareWorkOrderTool
from companion.dialogue.defaults import build_dialogue_port
from companion.dialogue.tools import (
    InMemoryWorkOrderTool,
    ToolError,
    WorkOrderReceipt,
    WorkOrderRequest,
)
from companion.platform.http import ContractError
from companion.system_one.mock import MockClassifier

VERIFIED = AuthContext(
    actor_id="pad_care_01",
    role="device",
    device_id="pad_care_01",
    room_id="room_a",
    elder_id="elder_care_a",
    binding_version=1,
    identity_mode="verified",
)
GENERIC = AuthContext(
    actor_id="pad_care_02",
    role="device",
    device_id="pad_care_02",
    room_id="room_b",
    identity_mode="generic",
)


class RecordingCarePort:
    def __init__(self, result: object | None = None, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, AuthContext, dict[str, object]]] = []
        self._result = result
        self._error = error

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        self.calls.append((operation, actor, arguments))
        if self._error is not None:
            raise self._error
        return self._result


def _order() -> Order:
    return Order(
        order_id="wo_care_1",
        elder_id="elder_care_a",
        building_id="building_a",
        source_event_id="turn_care_1",
        kind="help_request",
        detail="快来帮我",
        status="open",
        created_at=datetime.now(UTC),
        version=1,
    )


def _request() -> WorkOrderRequest:
    return WorkOrderRequest(kind="help_request", source_event_id="turn_care_1", detail="快来帮我")


async def test_care_tool_maps_contract_and_keeps_runtime_identity() -> None:
    care = RecordingCarePort(_order())
    receipt = await CareWorkOrderTool(care).create(_request(), VERIFIED)

    assert receipt == WorkOrderReceipt(order_id="wo_care_1", status="open")
    operation, actor, arguments = care.calls[0]
    assert operation == "create_work_order"
    assert actor is VERIFIED
    body = arguments["body"]
    assert isinstance(body, OrderIn)
    assert body.model_dump() == {
        "source_event_id": "turn_care_1",
        "kind": "help_request",
        "detail": "快来帮我",
    }


async def test_care_tool_accepts_mock_mapping_result() -> None:
    care = RecordingCarePort(
        {
            "order_id": "order_mock_1",
            "elder_id": "elder_care_a",
            "building_id": "building_a",
            "source_event_id": "turn_care_1",
            "kind": "help_request",
            "detail": "快来帮我",
            "status": "open",
            "assignee_id": None,
            "closed_at": None,
            "resolution": None,
            "created_at": datetime.now(UTC),
            "version": 1,
        }
    )
    receipt = await CareWorkOrderTool(care).create(_request(), VERIFIED)
    assert receipt == WorkOrderReceipt(order_id="order_mock_1", status="open")


async def test_care_tool_maps_contract_error_to_tool_error() -> None:
    care = RecordingCarePort(error=ContractError(403, "FORBIDDEN", "请先确认长者身份后再建单。"))
    with pytest.raises(ToolError) as failure:
        await CareWorkOrderTool(care).create(_request(), GENERIC)
    assert failure.value.code == "FORBIDDEN"


async def test_care_tool_maps_unavailable_port_to_tool_error() -> None:
    care = RecordingCarePort(error=HTTPException(503, "该功能的服务尚未接入。"))
    with pytest.raises(ToolError) as failure:
        await CareWorkOrderTool(care).create(_request(), VERIFIED)
    assert failure.value.code == "DEPENDENCY_UNAVAILABLE"


async def test_care_tool_rejects_unrecognized_result() -> None:
    care = RecordingCarePort(object())
    with pytest.raises(ToolError) as failure:
        await CareWorkOrderTool(care).create(_request(), VERIFIED)
    assert failure.value.code == "DEPENDENCY_UNAVAILABLE"


async def test_build_dialogue_port_uses_injected_care_port() -> None:
    care = RecordingCarePort(_order())
    port = build_dialogue_port(
        classifier=MockClassifier(),
        care=care,
        settings=Settings(s2_provider=""),
    )

    outcome = await port.execute(
        "create_dialogue",
        VERIFIED,
        {
            "body": DialogueIn(
                request_id="req_care_tool",
                thread_id="thread_care_tool",
                turn_id="turn_care_1",
                text="快来帮我",
            )
        },
    )

    assert isinstance(outcome, DialogueOut)
    assert outcome.route == "handoff"
    operation, _, arguments = care.calls[0]
    assert operation == "create_work_order"
    body = cast(OrderIn, arguments["body"])
    assert body.source_event_id == "turn_care_1"


async def test_explicit_work_order_tool_takes_precedence_over_care() -> None:
    care = RecordingCarePort(_order())
    explicit = InMemoryWorkOrderTool()
    port = build_dialogue_port(
        classifier=MockClassifier(),
        work_orders=explicit,
        care=care,
        settings=Settings(s2_provider=""),
    )

    outcome = await port.execute(
        "create_dialogue",
        VERIFIED,
        {
            "body": DialogueIn(
                request_id="req_tool_priority",
                thread_id="thread_tool_priority",
                turn_id="turn_tool_priority",
                text="快来帮我",
            )
        },
    )

    assert isinstance(outcome, DialogueOut)
    assert care.calls == []
    assert len(explicit.requests) == 1
