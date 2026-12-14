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
    "唱戏",
    "看戏",
    "越剧",
    "京剧",
    "黄梅戏",
    "昆曲",
    "电影",
    "老电影",
    "看片",
    "放一个",
    "放个",
    "放歌",
    "听歌",
    "唱歌",
    "唱个歌",
    "歌曲",
    "首歌",
    "音乐",
    "唱段",
)
# 播放中的语音控制：pad 播放器已支持这些 client_action，后端只补意图识别
MEDIA_PAUSE_KEYWORDS: tuple[str, ...] = ("暂停", "先停一下", "停一下播放", "别放了")
MEDIA_RESUME_KEYWORDS: tuple[str, ...] = ("继续播放", "继续放", "继续看", "接着放", "接着看")
MEDIA_NEXT_KEYWORDS: tuple[str, ...] = (
    "换一个",
    "换一段",
    "换一首",
    "换片",
    "下一个",
    "下一段",
    "下一首",
)
MEDIA_VOLUME_UP_KEYWORDS: tuple[str, ...] = (
    "声音大一点",
    "声音大点",
    "大声一点",
    "大声点",
    "音量调大",
    "调大音量",
)
MEDIA_VOLUME_DOWN_KEYWORDS: tuple[str, ...] = (
    "声音小一点",
    "声音小点",
    "小声一点",
    "小声点",
    "音量调小",
    "调小音量",
)
# 片库没有的剧种：诚实告知并推荐现有素材，绝不拿其他剧种冒充
UNAVAILABLE_MEDIA_GENRES: tuple[str, ...] = ("越剧", "黄梅戏", "评剧", "豫剧", "川剧", "粤剧")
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
        control = self._media_control_rule(normalized)
        if control is not None:
            return control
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

    @staticmethod
    def _media_control_rule(normalized: str) -> RuleOutcome | None:
        """播放中的语音控制；pad 播放器按 client_action 执行，无副作用。"""
        if any(keyword in normalized for keyword in MEDIA_PAUSE_KEYWORDS):
            return RuleOutcome(
                rule_id="media.pause",
                route="direct",
                reply_text="好的，先暂停～",
                client_action=MediaAction(type="pause"),
            )
        if any(keyword in normalized for keyword in MEDIA_RESUME_KEYWORDS):
            return RuleOutcome(
                rule_id="media.resume",
                route="direct",
                reply_text="好的，继续播放～",
                client_action=MediaAction(type="resume"),
            )
        if any(keyword in normalized for keyword in MEDIA_NEXT_KEYWORDS):
            # next 由 pad 按当前播放项推进，后端不需要预知 media_id
            return RuleOutcome(
                rule_id="media.next",
                route="direct",
                reply_text="好的，换一个～",
                client_action=MediaAction(type="next"),
            )
        if any(keyword in normalized for keyword in MEDIA_VOLUME_UP_KEYWORDS):
            return RuleOutcome(
                rule_id="media.volume_up",
                route="direct",
                reply_text="好的，声音大一点。",
                client_action=MediaAction(type="set_volume", volume=1.0),
            )
        if any(keyword in normalized for keyword in MEDIA_VOLUME_DOWN_KEYWORDS):
            return RuleOutcome(
                rule_id="media.volume_down",
                route="direct",
                reply_text="好的，声音小一点。",
                client_action=MediaAction(type="set_volume", volume=0.5),
            )
        return None

    async def _media_rule(self, normalized: str) -> RuleOutcome:
        choice = await self._media.resolve(normalized)
        if choice is None:
            missing = next(
                (genre for genre in UNAVAILABLE_MEDIA_GENRES if genre in normalized), None
            )
            reply = (
                f"现在没有{missing}的节目，咱们有京剧、昆曲和老电影，您想听哪一个？"
                if missing is not None
                else "您想听什么剧种，或者想看什么电影？现在有京剧、昆曲和老电影。"
            )
            return RuleOutcome(
                rule_id="media.clarify",
                route="clarify",
                reply_text=reply,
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
