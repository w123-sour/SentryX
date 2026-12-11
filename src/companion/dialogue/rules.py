"""Deterministic rules: weather, media, own medication, and help requests.

These rules run before S1 and do not need a large model. Tool failures become
explicit fallback or UX-08 responses instead of fabricated success.
"""

from __future__ import annotations

from dataclasses import dataclass

from companion.contracts.ports import AuthContext
from companion.dialogue.api import MediaAction, Route
from companion.dialogue.tools import (
    MediaCatalog,
    MedicationReader,
    ToolError,
    WeatherQuery,
    WeatherTool,
    WorkOrderRequest,
    WorkOrderTool,
)
from companion.system_one.base import Intent

WEATHER_KEYWORDS: tuple[str, ...] = ("天气", "下雨", "气温", "冷不冷", "热不热")
MEDIA_KEYWORDS: tuple[str, ...] = (
    "听戏",
    "戏曲",
    "越剧",
    "京剧",
    "黄梅戏",
    "昆曲",
    "电影",
    "老电影",
    "看片",
    "放一个",
    "放个",
)
HELP_KEYWORDS: tuple[str, ...] = ("快来帮我", "来人", "求助", "帮我一下", "帮帮我", "需要帮助")
# 待机/关闭类指令：直接回 client_action.standby，让前端切回待机
STANDBY_KEYWORDS: tuple[str, ...] = (
    "关闭",
    "退出",
    "别说话",
    "别说了",
    "休息吧",
    "回去",
    "安静点",
    "停止",
    "等一下",
    "先不说",
    "待会再说",
)

UX_04 = "我现在暂时答不上来，您可以稍后重试或先使用文字。"
UX_08 = "暂时没能提交，请使用社区呼叫渠道。"
UX_09 = "已帮您呼叫工作人员，请稍等。"


@dataclass(frozen=True)
class RuleOutcome:
    rule_id: str
    route: Route
    reply_text: str
    needs_clarification: bool = False
    client_action: MediaAction | None = None
    tool_calls: tuple[str, ...] = ()
    personal_data_used: bool = False
    work_order_created: bool = False
    ux_code: str | None = None


class RuleEngine:
    def __init__(
        self,
        *,
        weather: WeatherTool,
        medications: MedicationReader,
        media: MediaCatalog,
        work_orders: WorkOrderTool,
    ) -> None:
        self._weather = weather
        self._medications = medications
        self._media = media
        self._work_orders = work_orders

    async def evaluate(self, text: str, actor: AuthContext, turn_id: str) -> RuleOutcome | None:
        normalized = text.strip()

        if any(keyword in normalized for keyword in WEATHER_KEYWORDS):
            return await self._weather_rule(actor)
        if any(keyword in normalized for keyword in STANDBY_KEYWORDS):
            return self._standby_rule()
        if actor.elder_id is not None and any(
            keyword in normalized for keyword in ("药", "吃药", "用药")
        ):
            return await self._medication_rule(actor)
        if any(keyword in normalized for keyword in MEDIA_KEYWORDS):
            return await self._media_rule(normalized)
        if any(keyword in normalized for keyword in HELP_KEYWORDS):
            return await self._help_rule(normalized, actor, turn_id)
        return None

    async def direct_by_intent(
        self, intent: Intent, text: str, actor: AuthContext, turn_id: str
    ) -> RuleOutcome | None:
        """Reuse deterministic tool handlers for high-confidence S1 intents."""

        if intent is Intent.WEATHER:
            return await self._weather_rule(actor)
        if intent is Intent.STANDBY:
            return self._standby_rule()
        if intent is Intent.MEDICATION and actor.elder_id is not None:
            return await self._medication_rule(actor)
        if intent in {Intent.OPERA, Intent.MOVIE}:
            return await self._media_rule(text.strip())
        return None

    async def _weather_rule(self, actor: AuthContext) -> RuleOutcome:
        try:
            reading = await self._weather.read(WeatherQuery(location="社区"), actor)
        except ToolError:
            return RuleOutcome(
                rule_id="weather.read",
                route="fallback",
                reply_text=UX_04,
                tool_calls=("weather.read",),
                ux_code="UX-04",
            )
        return RuleOutcome(
            rule_id="weather.read",
            route="direct",
            reply_text=f"{reading.location}天气：{reading.summary}",
            tool_calls=("weather.read",),
        )

    async def _medication_rule(self, actor: AuthContext) -> RuleOutcome:
        assert actor.elder_id is not None
        try:
            medications = await self._medications.list_active(actor.elder_id)
        except ToolError:
            return RuleOutcome(
                rule_id="medication.self",
                route="fallback",
                reply_text=UX_04,
                personal_data_used=True,
                ux_code="UX-04",
            )
        if medications:
            reply = "您需要服用：" + "；".join(medications) + "。"
        else:
            reply = "目前没有需要服用的药。"
        return RuleOutcome(
            rule_id="medication.self",
            route="direct",
            reply_text=reply,
            personal_data_used=True,
        )

    async def _media_rule(self, normalized: str) -> RuleOutcome:
        choice = await self._media.resolve(normalized)
        if choice is None:
            return RuleOutcome(
                rule_id="media.clarify",
                route="clarify",
                reply_text="您想听什么剧种，或者想看什么电影？",
                needs_clarification=True,
            )
        return RuleOutcome(
            rule_id="media.play",
            route="direct",
            reply_text=f"好的，为您播放{choice.title}。",
            client_action=MediaAction(type="play", media_id=choice.media_id),
            tool_calls=("media.search",),
        )

    async def _help_rule(self, normalized: str, actor: AuthContext, turn_id: str) -> RuleOutcome:
        request = WorkOrderRequest(kind="help_request", source_event_id=turn_id, detail=normalized)
        try:
            await self._work_orders.create(request, actor)
        except ToolError:
            return RuleOutcome(
                rule_id="care.work_order.create",
                route="handoff",
                reply_text=UX_08,
                tool_calls=("care.work_order.create",),
                ux_code="UX-08",
            )
        return RuleOutcome(
            rule_id="care.work_order.create",
            route="handoff",
            reply_text=UX_09,
            tool_calls=("care.work_order.create",),
            work_order_created=True,
            ux_code="UX-09",
        )

    @staticmethod
    def _standby_rule() -> RuleOutcome:
        """用户说'关闭/退出/别说了' → 直接回待机，不调大模型。"""
        return RuleOutcome(
            rule_id="session.standby",
            route="direct",
            reply_text="好的，我先休息啦～说一声小伴小伴我就回来。",
            client_action=MediaAction(type="standby"),
        )
