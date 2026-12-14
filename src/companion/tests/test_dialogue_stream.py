"""SSE 流式对话：增量事件、确定性整段下发、回退与鉴权。"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence

from httpx import ASGITransport, AsyncClient

from companion.contracts.ports import (
    AuthContext,
    DeviceLoginIn,
    LoginIn,
    LoginOut,
    PersonaRef,
)
from companion.dialogue.api import DialogueIn
from companion.dialogue.port import DialoguePort
from companion.dialogue.rules import RuleEngine
from companion.dialogue.s2 import ConversationTurn, S2Responder, StaticS2
from companion.dialogue.safety import SafetyGate
from companion.dialogue.tools import (
    InMemoryMedicationReader,
    InMemoryWorkOrderTool,
    StaticMediaCatalog,
    StaticWeatherTool,
)
from companion.dialogue.trace import InMemoryTraceSink
from companion.main import create_app
from companion.system_one.mock import MockClassifier

VERIFIED = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    room_id="room_a",
    elder_id="elder_demo_a",
    binding_version=1,
    identity_mode="verified",
)
FAMILY = AuthContext(actor_id="family_demo_a", role="family", identity_mode="generic")


class FakeAuth:
    async def authenticate(self, token: str) -> AuthContext | None:
        if token == "verified":
            return VERIFIED
        if token == "family":
            return FAMILY
        return None

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        return True

    async def login(self, payload: LoginIn) -> LoginOut | None:
        return None

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        return None

    async def persona_for(self, actor: AuthContext) -> PersonaRef | None:
        return None


class StreamingS2:
    """只实现流式接口；被调用 respond() 说明流式分支没生效。"""

    def __init__(self, pieces: tuple[str, ...]) -> None:
        self.pieces = pieces

    async def respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> str | None:
        raise AssertionError("流式 provider 不应调用 respond()")

    async def stream_respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> AsyncIterator[str]:
        for piece in self.pieces:
            yield piece


class EmptyStreamS2:
    """首帧前就失败的流：产出空文本，用于验证 UX-04 回退。"""

    async def respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> str | None:
        raise AssertionError("流式 provider 不应调用 respond()")

    async def stream_respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> AsyncIterator[str]:
        for _ in ():
            yield ""


def make_port(s2: S2Responder) -> tuple[DialoguePort, InMemoryTraceSink]:
    traces = InMemoryTraceSink()
    work_orders = InMemoryWorkOrderTool()
    rules = RuleEngine(
        weather=StaticWeatherTool(),
        medications=InMemoryMedicationReader(),
        media=StaticMediaCatalog(),
        work_orders=work_orders,
    )
    port = DialoguePort(
        classifier=MockClassifier(),
        safety=SafetyGate(),
        rules=rules,
        s2=s2,
        traces=traces,
        work_orders=work_orders,
    )
    return port, traces


def make_body(text: str, *, request_id: str = "req_stream") -> DialogueIn:
    return DialogueIn(
        request_id=request_id,
        thread_id="thread_stream",
        turn_id="turn_stream",
        text=text,
    )


def parse_sse(raw: str) -> list[tuple[str, dict[str, object]]]:
    events: list[tuple[str, dict[str, object]]] = []
    for frame in raw.split("\n\n"):
        if not frame.strip():
            continue
        event = "message"
        data_lines: list[str] = []
        for line in frame.splitlines():
            if line.startswith("event:"):
                event = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        if data_lines:
            events.append((event, json.loads("\n".join(data_lines))))
    return events


async def test_s2_stream_emits_deltas_then_done() -> None:
    port, traces = make_port(StreamingS2(("您", "慢慢说，", "我在听。")))
    events = [
        event
        async for event in port.stream(
            make_body("我想说说以前的事"), VERIFIED, trace_id="trace_stream"
        )
    ]
    assert [event.event for event in events] == ["delta", "delta", "delta", "done"]
    assert (
        "".join(str(event.data["text"]) for event in events if event.event == "delta")
        == "您慢慢说，我在听。"
    )
    assert events[-1].data["route"] == "agent"
    assert events[-1].data["reply_text"] == "您慢慢说，我在听。"
    trace = traces.records[-1]
    assert trace.escalated_to_s2 is True
    assert trace.s2_called is True
    assert trace.s2_first_text_ms is not None
    assert trace.ux_code is None


async def test_stream_is_idempotent_for_same_request_id() -> None:
    port, _ = make_port(StreamingS2(("好的。",)))
    first = [event async for event in port.stream(make_body("我想说说以前的事"), VERIFIED)]
    assert [event.event for event in first] == ["delta", "done"]

    replay = [event async for event in port.stream(make_body("我想说说以前的事"), VERIFIED)]
    assert [event.event for event in replay] == ["done"]
    assert replay[0].data["reply_text"] == "好的。"


async def test_deterministic_route_is_single_delta() -> None:
    port, traces = make_port(StreamingS2(("不该出现的模型文本",)))
    events = [event async for event in port.stream(make_body("今天天气怎么样"), VERIFIED)]
    assert [event.event for event in events] == ["delta", "done"]
    assert events[0].data["text"] == events[-1].data["reply_text"]
    assert events[-1].data["route"] == "direct"
    assert traces.records[-1].s2_called is False


async def test_media_play_action_reaches_sse_done_event() -> None:
    """pad 实际走 SSE：done 事件必须带 client_action，播放器才能自动打开。"""
    port, traces = make_port(StreamingS2(("不该出现的模型文本",)))
    events = [event async for event in port.stream(make_body("我想听京剧"), VERIFIED)]
    assert [event.event for event in events] == ["delta", "done"]
    assert events[-1].data["client_action"] == {
        "type": "play",
        "media_id": "media_opera_beijing_01",
        "volume": None,
    }
    assert traces.records[-1].rule_id == "media.play"
    assert traces.records[-1].s2_called is False


async def test_media_control_action_reaches_sse_done_event() -> None:
    port, _ = make_port(StreamingS2(("不该出现的模型文本",)))
    events = [event async for event in port.stream(make_body("换一个"), VERIFIED)]
    assert events[-1].data["client_action"] == {"type": "next", "media_id": None, "volume": None}


async def test_provider_without_stream_support_uses_single_delta() -> None:
    port, traces = make_port(StaticS2("我在听，您慢慢说。"))
    events = [event async for event in port.stream(make_body("我想说说以前的事"), VERIFIED)]
    assert [event.event for event in events] == ["delta", "done"]
    assert events[-1].data["route"] == "agent"
    assert traces.records[-1].s2_called is True


async def test_empty_stream_falls_back_to_ux04() -> None:
    port, traces = make_port(EmptyStreamS2())
    events = [event async for event in port.stream(make_body("我想说说以前的事"), VERIFIED)]
    assert [event.event for event in events] == ["delta", "done"]
    assert events[0].data["text"] == events[-1].data["reply_text"]
    assert events[-1].data["route"] == "fallback"
    assert traces.records[-1].ux_code == "UX-04"


async def test_http_sse_stream_and_role_guard() -> None:
    port, _ = make_port(StreamingS2(("我在", "听。")))
    app = create_app(authorizer=FakeAuth(), domain_ports={"dialogue": port})
    payload = {
        "request_id": "req_http",
        "thread_id": "thread_http",
        "turn_id": "turn_http",
        "text": "我想说说以前的事",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        assert (await client.post("/api/v1/dialogues/stream", json=payload)).status_code == 401
        denied = await client.post(
            "/api/v1/dialogues/stream",
            headers={"Authorization": "Bearer family"},
            json=payload,
        )
        assert denied.status_code == 403

        async with client.stream(
            "POST",
            "/api/v1/dialogues/stream",
            headers={"Authorization": "Bearer verified"},
            json=payload,
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            raw = (await response.aread()).decode()

    events = parse_sse(raw)
    assert [event for event, _ in events] == ["delta", "delta", "done"]
    assert "".join(str(data["text"]) for event, data in events if event == "delta") == "我在听。"
    assert events[-1][1]["route"] == "agent"
