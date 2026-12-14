"""多轮对话：S2 收到同线程历史、通用模式不串个人历史、待机清空、幂等不重复。"""

from __future__ import annotations

from collections.abc import Sequence

from companion.contracts.ports import AuthContext
from companion.dialogue.api import DialogueIn
from companion.dialogue.memory import InMemorySupportGateway
from companion.dialogue.port import DialoguePort
from companion.dialogue.rules import RuleEngine
from companion.dialogue.s1_adapter import SystemOneAdapter
from companion.dialogue.s2 import ConversationTurn
from companion.dialogue.safety import SafetyGate
from companion.dialogue.tools import (
    InMemoryMedicationReader,
    InMemoryWorkOrderTool,
    StaticMediaCatalog,
    StaticWeatherTool,
)
from companion.dialogue.trace import InMemoryTraceSink
from companion.security.guards import RuntimeContext
from companion.system_one.base import Decision, Intent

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


class EscalatingClassifier:
    """所有输入都判为低置信 → 固定升级 S2，方便验证上下文透传。"""

    def classify(self, text: str, ctx: RuntimeContext | None = None) -> Decision:
        return Decision(
            intent=Intent.CHAT,
            confidence=0.4,
            needs_escalation=True,
            model_version="fixture-escalate",
        )


class RecordingS2:
    def __init__(self) -> None:
        self.histories: list[tuple[ConversationTurn, ...]] = []

    async def respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> str | None:
        self.histories.append(tuple(history))
        return f"第{len(self.histories)}轮回复"


def make_port() -> tuple[DialoguePort, RecordingS2, InMemoryTraceSink]:
    traces = InMemoryTraceSink()
    support = InMemorySupportGateway()
    rules = RuleEngine(
        weather=StaticWeatherTool(),
        medications=InMemoryMedicationReader(),
        media=StaticMediaCatalog(),
        work_orders=InMemoryWorkOrderTool(),
        preferences=support,
        memory=support,
    )
    s2 = RecordingS2()
    port = DialoguePort(
        s1=SystemOneAdapter(EscalatingClassifier()),
        safety=SafetyGate(),
        rules=rules,
        s2=s2,
        traces=traces,
        work_orders=InMemoryWorkOrderTool(),
    )
    return port, s2, traces


def body(
    text: str, *, request_id: str, thread_id: str = "thread_multi", turn_id: str
) -> DialogueIn:
    return DialogueIn(
        request_id=request_id,
        thread_id=thread_id,
        turn_id=turn_id,
        text=text,
    )


async def test_s2_receives_previous_turns_in_same_thread() -> None:
    port, s2, traces = make_port()
    await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": body("我想说说以前的事", request_id="req_1", turn_id="turn_1")},
    )
    await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": body("接着说吧", request_id="req_2", turn_id="turn_2")},
    )

    assert s2.histories[0] == ()
    assert len(s2.histories[1]) == 1
    assert s2.histories[1][0].user == "我想说说以前的事"
    assert s2.histories[1][0].assistant == "第1轮回复"
    assert traces.records[-1].history_turns == 1


async def test_deterministic_rule_turn_is_remembered_for_followup() -> None:
    """天气等规则轮次也要进上下文，长者接着说"那明天呢"时模型才知道在聊天气。"""
    port, s2, _ = make_port()
    await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": body("今天天气怎么样", request_id="req_w", turn_id="turn_w")},
    )
    await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": body("那明天呢", request_id="req_w2", turn_id="turn_w2")},
    )
    assert len(s2.histories[-1]) == 1
    assert "天气" in s2.histories[-1][0].user


async def test_generic_session_never_carries_personal_history() -> None:
    port, s2, traces = make_port()
    for index in (1, 2):
        await port.execute(
            "create_dialogue",
            GENERIC,
            {
                "body": body(
                    "我想说说以前的事",
                    request_id=f"req_g{index}",
                    thread_id="thread_generic",
                    turn_id=f"turn_g{index}",
                )
            },
        )
    assert s2.histories == [(), ()]
    assert all(trace.history_turns == 0 for trace in traces.records)


async def test_idempotent_replay_does_not_duplicate_history() -> None:
    port, s2, _ = make_port()
    payload: dict[str, object] = {
        "body": body("我想说说以前的事", request_id="req_same", turn_id="turn_same")
    }
    await port.execute("create_dialogue", VERIFIED, payload)
    await port.execute("create_dialogue", VERIFIED, payload)
    assert len(s2.histories) == 1

    await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": body("接着说", request_id="req_next", turn_id="turn_next")},
    )
    assert len(s2.histories[-1]) == 1


async def test_standby_clears_thread_history() -> None:
    port, s2, _ = make_port()
    await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": body("我想说说以前的事", request_id="req_a", turn_id="turn_a")},
    )
    await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": body("关闭", request_id="req_standby", turn_id="turn_standby")},
    )
    await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": body("我又回来了", request_id="req_b", turn_id="turn_b")},
    )
    assert s2.histories[-1] == ()


async def test_handoff_turn_is_not_remembered() -> None:
    port, s2, _ = make_port()
    await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": body("我胸痛，喘不上气", request_id="req_sos", turn_id="turn_sos")},
    )
    await port.execute(
        "create_dialogue",
        VERIFIED,
        {"body": body("我想说说以前的事", request_id="req_after", turn_id="turn_after")},
    )
    assert s2.histories[-1] == ()


async def test_history_is_capped_to_max_turns() -> None:
    port, s2, _ = make_port()
    for index in range(10):
        await port.execute(
            "create_dialogue",
            VERIFIED,
            {
                "body": body(
                    f"第{index}句闲聊",
                    request_id=f"req_cap_{index}",
                    turn_id=f"turn_cap_{index}",
                )
            },
        )
    assert len(s2.histories[-1]) == 8
    assert s2.histories[-1][-1].user == "第8句闲聊"
