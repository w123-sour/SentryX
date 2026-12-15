"""Day09 S2 function calling: read-only tools, budget, dedup and care plan reads."""

from __future__ import annotations

import asyncio
import json
from datetime import date
from typing import Any

import httpx
import pytest

from companion.care.api import PlanList
from companion.config import Settings
from companion.contracts.ports import AuthContext
from companion.dialogue.api import DialogueIn, DialogueOut
from companion.dialogue.care_tools import CareMedicationReader
from companion.dialogue.defaults import build_dialogue_port
from companion.dialogue.s2 import OpenAICompatibleS2
from companion.dialogue.s2_tools import S2ToolRegistry
from companion.dialogue.tools import (
    MediaCatalog,
    MedicationReader,
    StaticMediaCatalog,
    StaticWeatherTool,
    ToolError,
)
from companion.dialogue.trace import InMemoryTraceSink
from companion.platform.http import ContractError

VERIFIED = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    room_id="room_a",
    elder_id="elder_demo_a",
    binding_version=1,
    identity_mode="verified",
)
GENERIC = AuthContext(
    actor_id="pad_demo_02",
    role="device",
    device_id="pad_demo_02",
    room_id="room_b",
    identity_mode="generic",
)
TODAY = date(2026, 12, 15)

_ACTIVE: dict[str, object] = {
    "plan_id": "plan_1",
    "elder_id": "elder_demo_a",
    "medication_label": "降压药 1 片",
    "schedule_times": ["08:00", "20:00"],
    "starts_on": "2026-01-01",
    "ends_on": None,
    "status": "active",
    "version": 1,
}
_LATE: dict[str, object] = {
    "plan_id": "plan_2",
    "elder_id": "elder_demo_a",
    "medication_label": "阿司匹林",
    "schedule_times": ["21:00"],
    "starts_on": "2026-01-01",
    "ends_on": None,
    "status": "active",
    "version": 1,
}
_EXPIRED: dict[str, object] = {
    "plan_id": "plan_3",
    "elder_id": "elder_demo_a",
    "medication_label": "感冒药",
    "schedule_times": ["12:00"],
    "starts_on": "2026-01-01",
    "ends_on": "2026-06-30",
    "status": "active",
    "version": 1,
}


class _FakeCarePort:
    """同合同 Care 端口：只实现 list_plans，其余按未实现处理。"""

    def __init__(self, plans: list[dict[str, object]]) -> None:
        self.plans = plans
        self.calls: list[tuple[str, AuthContext, dict[str, object]]] = []
        self.failure: Exception | None = None
        self.result: object | None = None

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        self.calls.append((operation, actor, arguments))
        if self.failure is not None:
            raise self.failure
        if operation != "list_plans":
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", f"care.{operation} 未实现")
        if self.result is not None:
            return self.result
        return {"items": self.plans, "total": len(self.plans), "limit": 20, "offset": 0}


class _CountingReader:
    def __init__(self, items: tuple[str, ...] = ("降压药（08:00）",)) -> None:
        self.calls = 0
        self._items = list(items)

    async def list_active(self, auth_context: AuthContext) -> list[str]:
        self.calls += 1
        return list(self._items)


class _SlowReader:
    async def list_active(self, auth_context: AuthContext) -> list[str]:
        await asyncio.sleep(0.05)
        return []


class _FailingReader:
    async def list_active(self, auth_context: AuthContext) -> list[str]:
        raise ToolError("UPSTREAM_SECRET", "上游内部堆栈细节")


class _CountingCatalog:
    def __init__(self) -> None:
        self.calls = 0

    async def resolve(self, text: str) -> None:
        self.calls += 1
        return None


def _tool_call(call_id: str, name: str, arguments: str) -> dict[str, object]:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": arguments},
    }


def _message(content: str | None = None, calls: list[dict[str, object]] | None = None) -> dict:
    message: dict[str, object] = {"role": "assistant", "content": content}
    if calls is not None:
        message["tool_calls"] = calls
    return {"choices": [{"message": message}]}


def _provider(handler: Any, tools: S2ToolRegistry, max_tool_calls: int = 8) -> OpenAICompatibleS2:
    return OpenAICompatibleS2(
        api_key="test-key",
        base_url="https://s2.example/v1",
        model="test-model",
        timeout_ms=500,
        transport=httpx.MockTransport(handler),
        tools=tools,
        max_tool_calls=max_tool_calls,
    )


def _registry(
    *, medications: MedicationReader | None = None, media: MediaCatalog | None = None
) -> S2ToolRegistry:
    return S2ToolRegistry(
        medications=medications if medications is not None else _CountingReader(),
        weather=StaticWeatherTool(),
        media=media if media is not None else StaticMediaCatalog(),
        timeout_ms=200,
    )


# ---------------- 工具注册表：授权与错误收口 ----------------


def test_schema_only_exposes_read_tools() -> None:
    names = {
        entry["function"]["name"]  # type: ignore[index]
        for entry in _registry().schema()
    }
    assert names == {"list_my_medications", "read_weather", "search_media"}
    assert "create_work_order" not in names
    assert "notify_family" not in names


async def test_medication_tool_requires_verified_identity() -> None:
    reader = _CountingReader()
    result = json.loads(
        await _registry(medications=reader).call("list_my_medications", {}, GENERIC)
    )
    assert result == {"error": "FORBIDDEN"}
    assert reader.calls == 0


async def test_medication_tool_returns_plan_without_identity() -> None:
    registry = _registry(medications=_CountingReader(("降压药（08:00）",)))
    raw = await registry.call("list_my_medications", {}, VERIFIED)
    assert json.loads(raw) == {"medications": ["降压药（08:00）"], "count": 1}
    assert "elder_demo_a" not in raw
    assert "pad_demo_01" not in raw


async def test_weather_and_media_tools() -> None:
    registry = _registry()
    weather = json.loads(await registry.call("read_weather", {"location": "社区"}, VERIFIED))
    assert "晴" in weather["summary"]

    opera = json.loads(await registry.call("search_media", {"query": "京剧"}, VERIFIED))
    assert opera["found"] is True
    assert opera["title"] == "京剧·武生亮相"

    missing = json.loads(await registry.call("search_media", {"query": "越剧"}, VERIFIED))
    assert missing == {"found": False}


async def test_unknown_tool_and_invalid_arguments() -> None:
    registry = _registry()
    assert json.loads(await registry.call("drop_table", {}, VERIFIED)) == {"error": "UNKNOWN_TOOL"}
    assert json.loads(await registry.call("read_weather", {}, VERIFIED)) == {
        "error": "INVALID_ARGUMENTS"
    }
    assert json.loads(await registry.call("search_media", {"query": "  "}, VERIFIED)) == {
        "error": "INVALID_ARGUMENTS"
    }


async def test_tool_timeout_is_capped() -> None:
    registry = S2ToolRegistry(medications=_SlowReader(), timeout_ms=1)
    result = json.loads(await registry.call("list_my_medications", {}, VERIFIED))
    assert result == {"error": "TOOL_TIMEOUT"}


async def test_tool_error_message_never_leaks() -> None:
    registry = _registry(medications=_FailingReader())
    raw = await registry.call("list_my_medications", {}, VERIFIED)
    assert json.loads(raw) == {"error": "UPSTREAM_SECRET"}
    assert "内部堆栈" not in raw


# ---------------- 工具循环：调用、预算与防重复 ----------------


async def test_loop_executes_tool_then_answers() -> None:
    requests: list[dict] = []
    reader = _CountingReader()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200, json=_message(None, [_tool_call("call_1", "list_my_medications", "{}")])
            )
        return httpx.Response(200, json=_message("您早上八点吃降压药。"))

    reply = await _provider(handler, _registry(medications=reader)).respond(
        "我今天几点吃药", VERIFIED
    )

    assert reply == "您早上八点吃降压药。"
    assert reader.calls == 1
    assert len(requests) == 2
    assert requests[0]["tools"][0]["function"]["name"] == "list_my_medications"
    assert "先调用提供的工具" in requests[0]["messages"][0]["content"]
    tool_messages = [m for m in requests[1]["messages"] if m["role"] == "tool"]
    assert tool_messages and "降压药" in tool_messages[0]["content"]
    assert tool_messages[0]["tool_call_id"] == "call_1"
    encoded = json.dumps(requests, ensure_ascii=False)
    assert "elder_demo_a" not in encoded
    assert "pad_demo_01" not in encoded


async def test_budget_stops_at_max_tool_calls_and_closes_without_tools() -> None:
    requests: list[dict] = []
    media = _CountingCatalog()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if "tools" not in body:
            return httpx.Response(200, json=_message("好的，我先说到这里。"))
        index = len(requests)
        return httpx.Response(
            200,
            json=_message(
                None,
                [
                    _tool_call(
                        f"call_{index}", "search_media", json.dumps({"query": f"第{index}次"})
                    )
                ],
            ),
        )

    reply = await _provider(handler, _registry(media=media)).respond("有什么能看的", VERIFIED)

    assert reply == "好的，我先说到这里。"
    assert media.calls == 8
    assert "tools" not in requests[-1]
    assert len(requests) == 9


async def test_duplicate_call_is_not_executed_twice() -> None:
    requests: list[dict] = []
    reader = _CountingReader()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) <= 2:
            return httpx.Response(
                200, json=_message(None, [_tool_call("call_1", "list_my_medications", "{}")])
            )
        return httpx.Response(200, json=_message("好，我知道了。"))

    reply = await _provider(handler, _registry(medications=reader)).respond("我吃什么药", VERIFIED)

    assert reply == "好，我知道了。"
    assert reader.calls == 1
    tool_messages = [m for m in requests[2]["messages"] if m["role"] == "tool"]
    assert json.loads(tool_messages[-1]["content"]) == {"error": "DUPLICATE_CALL"}


async def test_malformed_arguments_do_not_execute_tool() -> None:
    requests: list[dict] = []
    reader = _CountingReader()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_message(None, [_tool_call("call_1", "list_my_medications", "not-json")]),
            )
        return httpx.Response(200, json=_message("我先帮您问问护士。"))

    reply = await _provider(handler, _registry(medications=reader)).respond("我吃什么药", VERIFIED)

    assert reply == "我先帮您问问护士。"
    assert reader.calls == 0
    tool_messages = [m for m in requests[1]["messages"] if m["role"] == "tool"]
    assert json.loads(tool_messages[-1]["content"]) == {"error": "INVALID_ARGUMENTS"}


async def test_provider_failure_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    reply = await _provider(handler, _registry()).respond("陪我聊聊", VERIFIED)
    assert reply is None


async def test_stream_degrades_to_single_chunk_with_tools() -> None:
    reader = _CountingReader()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "tools" in body and not any(m["role"] == "tool" for m in body["messages"]):
            return httpx.Response(
                200, json=_message(None, [_tool_call("call_1", "list_my_medications", "{}")])
            )
        return httpx.Response(200, json=_message("您早上八点吃降压药。"))

    provider = _provider(handler, _registry(medications=reader))
    chunks = [piece async for piece in provider.stream_respond("我今天几点吃药", VERIFIED)]

    assert chunks == ["您早上八点吃降压药。"]
    assert reader.calls == 1


async def test_s2_tool_calls_are_written_into_trace() -> None:
    traces = InMemoryTraceSink()
    reader = _CountingReader()

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if not any(message["role"] == "tool" for message in body["messages"]):
            return httpx.Response(
                200, json=_message(None, [_tool_call("call_1", "list_my_medications", "{}")])
            )
        return httpx.Response(200, json=_message("您早上八点吃降压药。"))

    port = build_dialogue_port(
        s2=_provider(handler, _registry(medications=reader)),
        traces=traces,
        settings=Settings(s2_provider=""),
    )
    outcome = await port.execute(
        "create_dialogue",
        VERIFIED,
        {
            "body": DialogueIn(
                request_id="req_trace_1",
                thread_id="thread_trace_1",
                turn_id="turn_trace_1",
                text="我今天心里有点闷，想聊聊",
            )
        },
    )

    assert isinstance(outcome, DialogueOut)
    assert outcome.route == "agent"
    assert traces.records[-1].tool_calls == ["list_my_medications"]


# ---------------- Care 用药计划读取 ----------------


async def test_care_reader_reads_active_plans_and_strips_dose() -> None:
    port = _FakeCarePort([_ACTIVE, _LATE, _EXPIRED])
    reader = CareMedicationReader(port, today=lambda: TODAY)

    items = await reader.list_active(VERIFIED)

    assert items == ["降压药（08:00、20:00）", "阿司匹林（21:00）"]
    operation, actor, arguments = port.calls[0]
    assert operation == "list_plans"
    assert actor is VERIFIED
    assert arguments["elder_id"] == "elder_demo_a"
    filters = arguments["filters"]
    assert isinstance(filters, PlanList)
    assert filters.status == "active"


async def test_care_reader_requires_identity_and_skips_port() -> None:
    port = _FakeCarePort([_ACTIVE])
    reader = CareMedicationReader(port, today=lambda: TODAY)

    with pytest.raises(ToolError) as error:
        await reader.list_active(GENERIC)

    assert error.value.code == "FORBIDDEN"
    assert port.calls == []


async def test_care_reader_maps_contract_and_shape_errors() -> None:
    denied = _FakeCarePort([])
    denied.failure = ContractError(403, "FORBIDDEN", "无权访问")
    with pytest.raises(ToolError) as error:
        await CareMedicationReader(denied, today=lambda: TODAY).list_active(VERIFIED)
    assert error.value.code == "FORBIDDEN"

    broken = _FakeCarePort([])
    broken.result = "oops"
    with pytest.raises(ToolError) as error:
        await CareMedicationReader(broken, today=lambda: TODAY).list_active(VERIFIED)
    assert error.value.code == "DEPENDENCY_UNAVAILABLE"


async def test_dialogue_port_reads_real_care_plans_for_medication_question() -> None:
    port = build_dialogue_port(
        care=_FakeCarePort([_ACTIVE]),
        settings=Settings(s2_provider=""),
    )

    outcome = await port.execute(
        "create_dialogue",
        VERIFIED,
        {
            "body": DialogueIn(
                request_id="req_care_1",
                thread_id="thread_care_1",
                turn_id="turn_care_1",
                text="我今天几点吃药",
            )
        },
    )

    assert isinstance(outcome, DialogueOut)
    assert outcome.route == "direct"
    assert "降压药（08:00、20:00）" in outcome.reply_text
    assert "1 片" not in outcome.reply_text
