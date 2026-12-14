"""Day04 real S2 tests: OpenAI-compatible wire, privacy, timeouts and fallback."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

import httpx
import pytest

from companion.config import Settings
from companion.contracts.ports import AuthContext
from companion.dialogue.api import DialogueIn, DialogueOut
from companion.dialogue.defaults import build_dialogue_port, build_s2
from companion.dialogue.s2 import ConversationTurn, OpenAICompatibleS2, UnavailableS2
from companion.dialogue.trace import InMemoryTraceSink

VERIFIED = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    room_id="room_a",
    elder_id="elder_demo_a",
    binding_version=1,
    identity_mode="verified",
)

Handler = Callable[[httpx.Request], httpx.Response]


def make_provider(handler: Handler) -> OpenAICompatibleS2:
    return OpenAICompatibleS2(
        api_key="test-key",
        base_url="https://s2.example/v1",
        model="test-model",
        timeout_ms=500,
        transport=httpx.MockTransport(handler),
    )


async def test_provider_returns_playable_text_without_identity_fields() -> None:
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen["url"] = str(request.url)
        seen["authorization"] = request.headers.get("authorization")
        seen["body"] = body
        return httpx.Response(
            200, json={"choices": [{"message": {"content": " 我在听，您慢慢说。 "}}]}
        )

    reply = await make_provider(handler).respond("我今天有点闷", VERIFIED)

    assert reply == "我在听，您慢慢说。"
    assert seen["url"] == "https://s2.example/v1/chat/completions"
    assert seen["authorization"] == "Bearer test-key"
    body = seen["body"]
    assert isinstance(body, dict)
    assert body["model"] == "test-model"
    messages = body["messages"]
    assert isinstance(messages, list)
    assert [message["role"] for message in messages] == ["system", "user"]
    encoded = json.dumps(body, ensure_ascii=False)
    assert "elder_demo_a" not in encoded
    assert "pad_demo_01" not in encoded


async def test_provider_sends_history_as_alternating_messages() -> None:
    """多轮上下文按 user/assistant 交替拼接，仍不携带任何身份字段。"""
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "好"}}]})

    history = (
        ConversationTurn(user="我孙子叫小明", assistant="好的，我记住了。"),
        ConversationTurn(user="他几岁了", assistant="您说过他八岁。"),
    )
    await make_provider(handler).respond("他现在上几年级", VERIFIED, history)

    body = seen["body"]
    assert isinstance(body, dict)
    messages = body["messages"]
    assert isinstance(messages, list)
    assert [message["role"] for message in messages] == [
        "system",
        "user",
        "assistant",
        "user",
        "assistant",
        "user",
    ]
    assert messages[1]["content"] == "我孙子叫小明"
    assert messages[-1]["content"] == "他现在上几年级"
    encoded = json.dumps(body, ensure_ascii=False)
    assert "elder_demo_a" not in encoded
    assert "pad_demo_01" not in encoded


async def test_provider_timeout_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("fixture timeout", request=request)

    assert await make_provider(handler).respond("聊聊", VERIFIED) is None


async def test_provider_http_error_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    assert await make_provider(handler).respond("聊聊", VERIFIED) is None


async def test_provider_malformed_payload_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": []})

    assert await make_provider(handler).respond("聊聊", VERIFIED) is None


async def test_provider_empty_content_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "   "}}]})

    assert await make_provider(handler).respond("聊聊", VERIFIED) is None


async def test_thinking_disabled_is_passed_through() -> None:
    """配置 S2_THINKING=disabled 时透传 thinking.type（豆包等思考模型）。"""
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "好"}}]})

    provider = OpenAICompatibleS2(
        api_key="test-key",
        base_url="https://s2.example/v1",
        model="test-model",
        timeout_ms=500,
        thinking="disabled",
        transport=httpx.MockTransport(handler),
    )
    await provider.respond("聊聊", VERIFIED)
    body = seen["body"]
    assert isinstance(body, dict)
    assert body["thinking"] == {"type": "disabled"}


async def test_thinking_absent_by_default() -> None:
    """未配置时不带 thinking 字段——DeepSeek/Qwen 等不认该参数，多了会报错。"""
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "好"}}]})

    await make_provider(handler).respond("聊聊", VERIFIED)
    body = seen["body"]
    assert isinstance(body, dict)
    assert "thinking" not in body


async def test_cancelled_turn_propagates_without_a_reply() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await make_provider(handler).respond("聊聊", VERIFIED)


def test_provider_rejects_incomplete_configuration() -> None:
    with pytest.raises(ValueError):
        OpenAICompatibleS2(api_key="", base_url="https://s2.example", model="test-model")


def test_build_s2_requires_provider_and_all_credentials() -> None:
    missing_key = Settings(
        s2_provider="deepseek",
        s2_api_key="",
        s2_base_url="https://s2.example",
        s2_model="test-model",
    )
    assert isinstance(build_s2(missing_key), UnavailableS2)
    assert isinstance(build_s2(Settings(s2_provider="")), UnavailableS2)

    complete = Settings(
        s2_provider="deepseek",
        s2_api_key="test-key",
        s2_base_url="https://s2.example",
        s2_model="test-model",
    )
    assert isinstance(build_s2(complete), OpenAICompatibleS2)


async def test_complex_request_returns_s2_text_with_unchanged_wire_fields() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "我陪您说说话。"}}]})

    traces = InMemoryTraceSink()
    port = build_dialogue_port(s2=make_provider(handler), traces=traces)
    outcome = await port.execute(
        "create_dialogue",
        VERIFIED,
        {
            "body": DialogueIn(
                request_id="req_s2_ok",
                thread_id="thread_s2_ok",
                turn_id="turn_s2_ok",
                text="我今天心里有点闷，想聊聊",
            )
        },
    )

    assert isinstance(outcome, DialogueOut)
    assert outcome.route == "agent"
    assert outcome.reply_text == "我陪您说说话。"
    assert set(outcome.model_dump()) == {
        "reply_text",
        "route",
        "needs_clarification",
        "client_action",
    }
    trace = traces.records[-1]
    assert trace.escalated_to_s2 is True
    assert trace.s2_called is True


async def test_s2_failure_returns_safe_fallback_without_fabricating_reply() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    traces = InMemoryTraceSink()
    port = build_dialogue_port(s2=make_provider(handler), traces=traces)
    outcome = await port.execute(
        "create_dialogue",
        VERIFIED,
        {
            "body": DialogueIn(
                request_id="req_s2_down",
                thread_id="thread_s2_down",
                turn_id="turn_s2_down",
                text="我今天心里有点闷，想聊聊",
            )
        },
    )

    assert isinstance(outcome, DialogueOut)
    assert outcome.route == "fallback"
    assert outcome.needs_clarification is False
    assert outcome.reply_text
    assert traces.records[-1].ux_code == "UX-04"


async def test_sensitive_text_never_reaches_external_s2() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "不该出现"}}]})

    port = build_dialogue_port(s2=make_provider(handler))
    outcome = await port.execute(
        "create_dialogue",
        VERIFIED,
        {
            "body": DialogueIn(
                request_id="req_s2_sensitive",
                thread_id="thread_s2_sensitive",
                turn_id="turn_s2_sensitive",
                text="我胸痛，喘不上气",
            )
        },
    )

    assert isinstance(outcome, DialogueOut)
    assert outcome.route == "handoff"
    assert calls == []
