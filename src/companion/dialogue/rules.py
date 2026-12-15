"""Deterministic rules: weather, media, own medication, and help requests.

These rules run before S1 and do not need a large model. Tool failures become
explicit fallback or UX-08 responses instead of fabricated success.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from companion.contracts.ports import AuthContext
from companion.dialogue.api import MediaAction, Route
from companion.dialogue.memory import MemoryGateway, PreferenceGateway
from companion.dialogue.tools import (
    MediaCatalog,
    MediaChoice,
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

# 低敏偏好/长期记忆：只在明确句式下触发，避免把普通聊天误写进个人档案
PREFERENCE_WRITE_PREFIXES: tuple[str, ...] = (
    "记住我喜欢",
    "记住我爱",
    "我喜欢听",
    "我喜欢看",
    "我爱听",
    "我爱看",
    "我最爱听",
    "我最爱看",
)
PREFERENCE_NAME_PREFIXES: tuple[str, ...] = ("以后叫我", "以后喊我", "记住我叫")
PREFERENCE_READ_KEYWORDS: tuple[str, ...] = (
    "我喜欢什么",
    "我喜欢听什么",
    "我喜欢看什么",
    "你还记得我喜欢",
    "我有什么偏好",
    "你记得我叫什么",
)
MEMORY_ADD_PREFIXES: tuple[str, ...] = (
    "帮我记住",
    "你要记住",
    "记住，",
    "记住:",
    "记住：",
    "记住 ",
    "记住",
)
MEMORY_SEARCH_KEYWORDS: tuple[str, ...] = (
    "你还记得我说过",
    "你还记得我告诉过",
    "我说过什么",
    "我之前说过什么",
    "你记得我",
    "你还记得我孙子",
    "你还记得我孙女",
    "你还记得我儿子",
    "你还记得我女儿",
    "你还记得我老伴",
)
# 药量/剂量不进入长期记忆（PRD：记忆与召回不扩展到药量）
MEMORY_DOSE_KEYWORDS: tuple[str, ...] = (
    "毫克",
    "mg",
    "毫升",
    "ml",
    "药量",
    "剂量",
    "片药",
    "粒药",
)
MEDIA_PREFERENCE_KEY = "media_preference"
PREFERRED_NAME_KEY = "preferred_name"
GENERIC_PREFERENCE_KEY = "preference"
IDENTITY_MEMORY_REPLY = "得先确认一下您是哪位，我才能记住或说起您的事。"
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
    work_order_id: str | None = None
    ux_code: str | None = None


class RuleEngine:
    def __init__(
        self,
        *,
        weather: WeatherTool,
        medications: MedicationReader,
        media: MediaCatalog,
        work_orders: WorkOrderTool,
        preferences: PreferenceGateway | None = None,
        memory: MemoryGateway | None = None,
    ) -> None:
        self._weather = weather
        self._medications = medications
        self._media = media
        self._work_orders = work_orders
        self._preferences = preferences
        self._memory = memory

    async def evaluate(self, text: str, actor: AuthContext, turn_id: str) -> RuleOutcome | None:
        normalized = text.strip()

        if any(keyword in normalized for keyword in WEATHER_KEYWORDS):
            return await self._weather_rule(actor)
        if any(keyword in normalized for keyword in STANDBY_KEYWORDS):
            return self._standby_rule()
        control = self._media_control_rule(normalized)
        if control is not None:
            return control
        memory = await self._memory_rule(normalized, actor, turn_id)
        if memory is not None:
            return memory
        if actor.elder_id is not None and any(
            keyword in normalized for keyword in ("药", "吃药", "用药")
        ):
            return await self._medication_rule(actor)
        if any(keyword in normalized for keyword in MEDIA_KEYWORDS):
            return await self._media_rule(normalized, actor)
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
            return await self._media_rule(text.strip(), actor)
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

    # ---------- 偏好 / 长期记忆：只在明确句式下触发 ----------

    async def _memory_rule(self, text: str, actor: AuthContext, turn_id: str) -> RuleOutcome | None:
        wants_read = any(keyword in text for keyword in PREFERENCE_READ_KEYWORDS)
        preference = None if wants_read else self._preference_payload(text)
        content = None if preference is not None or wants_read else self._memory_content(text)
        wants_memory_search = not wants_read and content is None and self._wants_memory_search(text)
        if preference is None and not wants_read and content is None and not wants_memory_search:
            return None
        # 未注入网关时不改变既有路由（测试/演示的旧装配保持原样）
        if (preference is not None or wants_read) and self._preferences is None:
            return None
        if (content is not None or wants_memory_search) and self._memory is None:
            return None
        if actor.identity_mode != "verified" or actor.elder_id is None:
            return RuleOutcome(
                rule_id="memory.identity",
                route="clarify",
                reply_text=IDENTITY_MEMORY_REPLY,
                needs_clarification=True,
            )
        if preference is not None:
            return await self._remember_preference(actor, preference, turn_id)
        if wants_read:
            return await self._read_preferences(actor)
        if content is not None:
            return await self._add_memory(actor, content)
        assert wants_memory_search
        return await self._search_memory(actor, text)

    @staticmethod
    def _preference_payload(text: str) -> tuple[str, str, str] | None:
        """解析显式偏好写入，返回 (key, value, 回复类别)。"""
        for prefix in PREFERENCE_NAME_PREFIXES:
            index = text.find(prefix)
            if index >= 0:
                value = _clean_fragment(text[index + len(prefix) :])
                if value:
                    return PREFERRED_NAME_KEY, value[:100], "name"
        for prefix in PREFERENCE_WRITE_PREFIXES:
            index = text.find(prefix)
            if index < 0:
                continue
            value = _clean_fragment(text[index + len(prefix) :])
            if not value:
                return None
            genre = next(
                (item for item in (*UNAVAILABLE_MEDIA_GENRES, "京剧", "昆曲") if item in value),
                None,
            )
            if genre is not None:
                return MEDIA_PREFERENCE_KEY, genre, "media"
            if "电影" in value:
                return MEDIA_PREFERENCE_KEY, "电影", "media"
            return GENERIC_PREFERENCE_KEY, value[:100], "general"
        return None

    @staticmethod
    def _memory_content(text: str) -> str | None:
        for prefix in MEMORY_ADD_PREFIXES:
            index = text.find(prefix)
            if index >= 0:
                return _clean_fragment(text[index + len(prefix) :])
        return None

    @staticmethod
    def _wants_memory_search(text: str) -> bool:
        return any(keyword in text for keyword in MEMORY_SEARCH_KEYWORDS)

    async def _remember_preference(
        self, actor: AuthContext, payload: tuple[str, str, str], turn_id: str
    ) -> RuleOutcome:
        assert self._preferences is not None
        key, value, kind = payload
        try:
            await self._preferences.remember(actor, key=key, value=value, source_event_id=turn_id)
        except ToolError as error:
            return _memory_failure(error, "remember")
        reply = {
            "name": f"好的，以后我就叫您{value}。",
            "media": f"好的，我记住了，您喜欢听{value}。",
            "general": f"好的，我记住了，您喜欢{value}。",
        }[kind]
        return RuleOutcome(
            rule_id="preference.remember",
            route="direct",
            reply_text=reply,
            tool_calls=("services.remember_preference",),
            personal_data_used=True,
        )

    async def _read_preferences(self, actor: AuthContext) -> RuleOutcome:
        assert self._preferences is not None
        try:
            records = await self._preferences.list_active(actor)
        except ToolError as error:
            return _memory_failure(error, "recall")
        name = next((record.value for record in records if record.key == PREFERRED_NAME_KEY), None)
        media = next(
            (record.value for record in records if record.key == MEDIA_PREFERENCE_KEY), None
        )
        general = next(
            (record.value for record in records if record.key == GENERIC_PREFERENCE_KEY), None
        )
        parts = []
        if name:
            parts.append(f"您让我叫您{name}")
        if media:
            parts.append(f"您喜欢听{media}")
        if general:
            parts.append(f"您喜欢{general}")
        reply = "，".join(parts) + "。" if parts else "您还没告诉过我您的喜好，现在跟我说也来得及。"
        return RuleOutcome(
            rule_id="preference.read",
            route="direct",
            reply_text=reply,
            tool_calls=("services.get_preferences",),
            personal_data_used=True,
        )

    async def _add_memory(self, actor: AuthContext, content: str) -> RuleOutcome:
        assert self._memory is not None
        if len(content) < 2:
            return RuleOutcome(
                rule_id="memory.clarify",
                route="clarify",
                reply_text="您想让我记住什么？",
                needs_clarification=True,
            )
        if _looks_like_dose(content):
            return RuleOutcome(
                rule_id="memory.dose_refused",
                route="direct",
                reply_text="药量我记不住，您还是问护士更稳妥。",
            )
        try:
            await self._memory.add(actor, content, category=_memory_category(content))
        except ToolError as error:
            return _memory_failure(error, "add")
        return RuleOutcome(
            rule_id="memory.add",
            route="direct",
            reply_text="好的，我记住了。",
            tool_calls=("services.add_memory",),
            personal_data_used=True,
        )

    async def _search_memory(self, actor: AuthContext, text: str) -> RuleOutcome:
        assert self._memory is not None
        try:
            records = await self._memory.search(actor, text, limit=3)
        except ToolError as error:
            return _memory_failure(error, "search")
        contents = [record.content.strip() for record in records if record.content.strip()]
        if not contents:
            return RuleOutcome(
                rule_id="memory.search_empty",
                route="direct",
                reply_text="我一时想不起来了，您再跟我说一遍吧。",
                tool_calls=("services.search_memory",),
                personal_data_used=True,
            )
        joined = "；".join(content[:80] for content in contents[:2])
        return RuleOutcome(
            rule_id="memory.search",
            route="direct",
            reply_text=f"您之前跟我说过：{joined}。",
            tool_calls=("services.search_memory",),
            personal_data_used=True,
        )

    async def _preferred_media_choice(self, actor: AuthContext) -> MediaChoice | None:
        """未指定剧种时用本人有效偏好选片；偏好不可播则继续走澄清。"""
        if self._preferences is None or actor.identity_mode != "verified":
            return None
        try:
            records = await self._preferences.list_active(actor)
        except ToolError:
            return None
        for record in records:
            if record.key != MEDIA_PREFERENCE_KEY:
                continue
            choice = await self._media.resolve(record.value)
            if choice is not None:
                return choice
        return None

    async def _media_rule(self, normalized: str, actor: AuthContext) -> RuleOutcome:
        choice = await self._media.resolve(normalized)
        if choice is None and not any(genre in normalized for genre in UNAVAILABLE_MEDIA_GENRES):
            preferred = await self._preferred_media_choice(actor)
            if preferred is not None:
                return RuleOutcome(
                    rule_id="media.preference",
                    route="direct",
                    reply_text=f"好的，给您放您爱听的{preferred.title}。",
                    client_action=MediaAction(type="play", media_id=preferred.media_id),
                    tool_calls=("services.get_preferences", "media.search"),
                )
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
            receipt = await self._work_orders.create(request, actor)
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
            work_order_id=receipt.order_id,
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


_DOSE_PATTERN = re.compile(r"\d+\s*(?:片|粒|毫克|毫升|ml|mg)", re.IGNORECASE)


def _clean_fragment(text: str) -> str:
    return text.strip(" \t\r\n，。！？、,.!?；;：:")


def _looks_like_dose(text: str) -> bool:
    return bool(_DOSE_PATTERN.search(text)) or any(
        keyword in text for keyword in MEMORY_DOSE_KEYWORDS
    )


def _memory_category(content: str) -> str:
    if any(
        keyword in content
        for keyword in ("血压", "血糖", "糖尿病", "心脏", "过敏", "病史", "吃药", "用药")
    ):
        return "health"
    if any(
        keyword in content for keyword in ("儿子", "女儿", "孙子", "孙女", "老伴", "家人", "家属")
    ):
        return "family"
    return "note"


def _memory_failure(error: ToolError, action: str) -> RuleOutcome:
    """工具失败不伪造"已记住"；权限问题先收敛身份。"""
    if error.code == "FORBIDDEN":
        reply = IDENTITY_MEMORY_REPLY
    elif action in {"search", "recall"}:
        reply = "我这会儿想不起来了，您稍后再问我吧。"
    else:
        reply = "我这会儿没记住，您稍后再跟我说一遍吧。"
    return RuleOutcome(
        rule_id=f"memory.{action}_failed",
        route="fallback",
        reply_text=reply,
        ux_code="UX-04",
    )
