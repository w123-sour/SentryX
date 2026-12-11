"""本地 OpenAI 兼容 S1：解析、阈值兜底、坏输出与工厂降级。"""

from __future__ import annotations

import json

import httpx
import pytest

from companion.config import Settings
from companion.contracts.ports import AuthContext
from companion.dialogue.api import DialogueIn, DialogueOut
from companion.dialogue.defaults import build_dialogue_port
from companion.dialogue.s2 import StaticS2
from companion.system_one.base import Intent
from companion.system_one.mock import MockClassifier, get_classifier
from companion.system_one.openai_compat import (
    SYSTEM_ONE_PROMPT,
    EscalateAllClassifier,
    OpenAICompatibleSystemOne,
)

VERIFIED = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    room_id="room_a",
    elder_id="elder_demo_a",
    binding_version=1,
    identity_mode="verified",
)


def make_classifier(
    content: str,
    *,
    threshold: float = 0.85,
    seen: list[httpx.Request] | None = None,
) -> OpenAICompatibleSystemOne:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    return OpenAICompatibleSystemOne(
        provider="laya",
        base_url="http://127.0.0.1:11434/v1",
        model="laya-1b",
        confidence_threshold=threshold,
        transport=httpx.MockTransport(handler),
    )


def test_classify_parses_json_and_calls_chat_completions() -> None:
    seen: list[httpx.Request] = []
    classifier = make_classifier(
        '{"intent":"听戏","confidence":0.92,"is_sensitive":false,'
        '"needs_escalation":false,"privacy_constrained":false}',
        seen=seen,
    )
    decision = classifier.classify("我想听越剧")

    assert decision.intent is Intent.OPERA
    assert decision.confidence == pytest.approx(0.92)
    assert decision.needs_escalation is False
    assert decision.model_version == "laya:laya-1b"
    assert decision.latency_ms >= 0

    assert len(seen) == 1
    request = seen[0]
    assert request.url.path == "/v1/chat/completions"
    body = json.loads(request.content)
    assert body["model"] == "laya-1b"
    assert body["stream"] is False
    assert body["temperature"] == 0
    assert body["messages"][0]["content"] == SYSTEM_ONE_PROMPT
    assert body["messages"][1]["content"] == "我想听越剧"


def test_low_confidence_forces_escalation() -> None:
    classifier = make_classifier('{"intent":"其他","confidence":0.4,"needs_escalation":false}')
    decision = classifier.classify("我想说说以前的事")
    assert decision.needs_escalation is True


def test_fenced_json_and_intent_alias_are_accepted() -> None:
    classifier = make_classifier(
        '```json\n{"intent":"电影","confidence":0.9,"is_sensitive":true}\n```'
    )
    decision = classifier.classify("放个老电影")
    assert decision.intent is Intent.MOVIE
    assert decision.is_sensitive is True


@pytest.mark.parametrize(
    "content",
    [
        "抱歉，我不明白。",
        '{"intent":"听戏","confidence":1.5}',
        '{"intent":"唱歌","confidence":0.9}',
    ],
)
def test_bad_model_output_raises(content: str) -> None:
    with pytest.raises(ValueError):
        make_classifier(content).classify("随便说说")


def test_factory_builds_real_provider_only_when_configured() -> None:
    real = Settings(
        system_one_provider="laya",
        system_one_base_url="http://127.0.0.1:11434/v1",
        system_one_model="laya-1b",
    )
    assert isinstance(get_classifier(real), OpenAICompatibleSystemOne)

    incomplete = Settings(system_one_provider="laya", system_one_model="")
    fallback = get_classifier(incomplete)
    assert isinstance(fallback, EscalateAllClassifier)
    decision = fallback.classify("我想说说以前的事")
    assert decision.intent is Intent.OTHER
    assert decision.confidence == 0.0
    assert decision.needs_escalation is True

    assert isinstance(get_classifier(Settings(system_one_provider="mock")), MockClassifier)


async def test_dialogue_port_uses_configured_classifier_and_degrades_to_s2() -> None:
    # base_url/model 缺失 → 不抛 NotImplementedError，全部升级 S2（StaticS2 接住）
    port = build_dialogue_port(
        settings=Settings(system_one_provider="laya", system_one_base_url="", system_one_model=""),
        s2=StaticS2("我在听，您慢慢说。"),
    )
    outcome = await port.execute(
        "create_dialogue",
        VERIFIED,
        {
            "body": DialogueIn(
                request_id="req_s1_real",
                thread_id="thread_s1_real",
                turn_id="turn_s1_real",
                text="我想说说以前的事",
            )
        },
    )
    assert isinstance(outcome, DialogueOut)
    assert outcome.route == "agent"
    assert outcome.reply_text == "我在听，您慢慢说。"
