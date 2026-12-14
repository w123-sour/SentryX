"""偏好/长期记忆工具：显式句式、generic 短路、失败不伪造、真实 ServicesPort 直调。"""

from __future__ import annotations

from typing import NoReturn

import pytest

from companion.config import Settings
from companion.contracts.ports import AuthContext
from companion.dialogue.memory import (
    InMemorySupportGateway,
    ServicesSupportGateway,
)
from companion.dialogue.rules import RuleEngine
from companion.dialogue.tools import (
    InMemoryMedicationReader,
    InMemoryWorkOrderTool,
    StaticMediaCatalog,
    StaticWeatherTool,
    ToolError,
)
from companion.services.api import Memory, Preference
from companion.services.defaults import build_services_port

VERIFIED = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    room_id="room_a",
    elder_id="elder_demo_a",
    binding_version=1,
    identity_mode="verified",
)
OTHER = AuthContext(
    actor_id="pad_demo_02",
    role="device",
    device_id="pad_demo_02",
    room_id="room_b",
    elder_id="elder_demo_b",
    binding_version=1,
    identity_mode="verified",
)
GENERIC = AuthContext(
    actor_id="pad_demo_03",
    role="device",
    device_id="pad_demo_03",
    room_id="room_c",
    identity_mode="generic",
)


class CountingSupportGateway(InMemorySupportGateway):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []

    async def list_active(self, actor: AuthContext) -> list[Preference]:
        self.calls.append("list_active")
        return await super().list_active(actor)

    async def remember(
        self, actor: AuthContext, *, key: str, value: str, source_event_id: str
    ) -> Preference:
        self.calls.append("remember")
        return await super().remember(actor, key=key, value=value, source_event_id=source_event_id)

    async def add(self, actor: AuthContext, content: str, *, category: str | None = None) -> Memory:
        self.calls.append("add")
        return await super().add(actor, content, category=category)

    async def search(
        self, actor: AuthContext, query: str, *, limit: int = 5, category: str | None = None
    ) -> list[Memory]:
        self.calls.append("search")
        return await super().search(actor, query, limit=limit, category=category)


class FailingSupportGateway:
    def __init__(self, code: str = "DEPENDENCY_UNAVAILABLE") -> None:
        self.code = code

    def _fail(self) -> NoReturn:
        raise ToolError(self.code, "fixture down")

    async def list_active(self, actor: AuthContext) -> list[Preference]:
        self._fail()

    async def remember(
        self, actor: AuthContext, *, key: str, value: str, source_event_id: str
    ) -> Preference:
        self._fail()

    async def add(self, actor: AuthContext, content: str, *, category: str | None = None) -> Memory:
        self._fail()

    async def search(
        self, actor: AuthContext, query: str, *, limit: int = 5, category: str | None = None
    ) -> list[Memory]:
        self._fail()


def make_rules(preferences: object | None = None, memory: object | None = None) -> RuleEngine:
    return RuleEngine(
        weather=StaticWeatherTool(),
        medications=InMemoryMedicationReader(),
        media=StaticMediaCatalog(),
        work_orders=InMemoryWorkOrderTool(),
        preferences=preferences,  # type: ignore[arg-type]
        memory=memory,  # type: ignore[arg-type]
    )


async def test_explicit_memory_write_and_recall() -> None:
    gateway = CountingSupportGateway()
    rules = make_rules(preferences=gateway, memory=gateway)

    written = await rules.evaluate("记住，我孙子叫小明", VERIFIED, "turn_add")
    assert written is not None
    assert written.route == "direct"
    assert "记住了" in written.reply_text
    assert written.tool_calls == ("services.add_memory",)
    assert written.personal_data_used is True
    assert gateway.calls == ["add"]

    recalled = await rules.evaluate("你还记得我孙子叫什么吗", VERIFIED, "turn_search")
    assert recalled is not None
    assert recalled.route == "direct"
    assert "小明" in recalled.reply_text
    assert recalled.tool_calls == ("services.search_memory",)


async def test_explicit_preference_write_and_read() -> None:
    gateway = CountingSupportGateway()
    rules = make_rules(preferences=gateway, memory=gateway)

    written = await rules.evaluate("我喜欢听京剧", VERIFIED, "turn_pref")
    assert written is not None
    assert written.route == "direct"
    assert written.tool_calls == ("services.remember_preference",)
    assert "京剧" in written.reply_text

    read = await rules.evaluate("我喜欢什么", VERIFIED, "turn_read")
    assert read is not None
    assert "您喜欢听京剧" in read.reply_text
    assert read.tool_calls == ("services.get_preferences",)


async def test_media_uses_active_preference_when_genre_unspecified() -> None:
    gateway = InMemorySupportGateway()
    rules = make_rules(preferences=gateway, memory=gateway)
    await rules.evaluate("我喜欢听京剧", VERIFIED, "turn_pref")

    outcome = await rules.evaluate("我想听戏", VERIFIED, "turn_play")
    assert outcome is not None
    assert outcome.route == "direct"
    assert outcome.rule_id == "media.preference"
    assert outcome.client_action is not None
    assert outcome.client_action.media_id == "media_opera_beijing_01"
    assert "services.get_preferences" in outcome.tool_calls


async def test_explicit_missing_genre_wins_over_preference() -> None:
    gateway = InMemorySupportGateway()
    rules = make_rules(preferences=gateway, memory=gateway)
    await rules.evaluate("我喜欢听京剧", VERIFIED, "turn_pref")

    outcome = await rules.evaluate("我想听越剧", VERIFIED, "turn_yue")
    assert outcome is not None
    assert outcome.route == "clarify"
    assert outcome.client_action is None


async def test_generic_identity_short_circuits_without_tool_calls() -> None:
    gateway = CountingSupportGateway()
    rules = make_rules(preferences=gateway, memory=gateway)

    outcome = await rules.evaluate("记住，我孙子叫小明", GENERIC, "turn_generic")
    assert outcome is not None
    assert outcome.route == "clarify"
    assert gateway.calls == []


async def test_tool_failure_never_claims_memory_saved() -> None:
    failing = FailingSupportGateway()
    rules = make_rules(preferences=failing, memory=failing)

    outcome = await rules.evaluate("记住，我孙子叫小明", VERIFIED, "turn_fail")
    assert outcome is not None
    assert outcome.route == "fallback"
    assert "没记住" in outcome.reply_text
    assert "我记住了" not in outcome.reply_text


async def test_search_failure_returns_honest_fallback() -> None:
    failing = FailingSupportGateway()
    rules = make_rules(preferences=failing, memory=failing)

    outcome = await rules.evaluate("你还记得我孙子叫什么吗", VERIFIED, "turn_search_fail")
    assert outcome is not None
    assert outcome.route == "fallback"
    assert "想不起来" in outcome.reply_text


async def test_dose_is_not_written_to_memory() -> None:
    gateway = CountingSupportGateway()
    rules = make_rules(preferences=gateway, memory=gateway)

    outcome = await rules.evaluate("记住我吃降压药2片", VERIFIED, "turn_dose")
    assert outcome is not None
    assert "药量" in outcome.reply_text
    assert gateway.calls == []


async def test_services_gateway_writes_and_searches_via_real_port() -> None:
    """真实 ServicesPort（内存仓储 + MockEmbeddingAdapter）直调闭环。"""
    port = build_services_port(Settings(), session_factory=None)
    gateway = ServicesSupportGateway(port)

    preference = await gateway.remember(
        VERIFIED, key="media_preference", value="京剧", source_event_id="evt_pref"
    )
    assert preference.value == "京剧"
    records = await gateway.list_active(VERIFIED)
    assert [record.value for record in records] == ["京剧"]

    memory = await gateway.add(VERIFIED, "我孙子叫小明", category="family")
    assert memory.elder_id == VERIFIED.elder_id
    found = await gateway.search(VERIFIED, "我孙子叫什么", limit=3)
    assert any("小明" in record.content for record in found)

    # 跨人隔离：另一名长者的偏好/记忆都读不到
    assert await gateway.list_active(OTHER) == []
    assert await gateway.search(OTHER, "我孙子叫什么", limit=3) == []

    # generic 在工具层就短路，不进入 services
    with pytest.raises(ToolError) as denied:
        await gateway.add(GENERIC, "通用模式不该写入")
    assert denied.value.code == "FORBIDDEN"
