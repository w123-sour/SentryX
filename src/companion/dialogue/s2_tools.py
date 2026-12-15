"""S2 function calling 的只读工具注册表：授权、参数校验与超时都收在这一层。

只有读工具注册给模型：用药、天气、片库检索。建单、家属推送、用药确认等写操作
仍走确定性规则与已授权的 Care/Services 端口，模型无权越级产生副作用。
工具结果只含业务字段，不带 elder_id、房间号或任何身份标识。
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol, TypeVar

from companion.contracts.ports import AuthContext
from companion.dialogue.tools import (
    MediaCatalog,
    MedicationReader,
    ToolError,
    WeatherQuery,
    WeatherTool,
)

logger = logging.getLogger(__name__)

TOOL_MEDICATIONS = "list_my_medications"
TOOL_WEATHER = "read_weather"
TOOL_MEDIA = "search_media"

_MAX_LOCATION = 128
_MAX_QUERY = 128

_T = TypeVar("_T")

# 请求级工具轨迹：DialoguePort 在 S2 调用期间挂上 trace.tool_calls，
# 工具层只往里追加工具名。用 ContextVar 而不是给 S2Responder 加参数，
# 这样协议边界保持狭窄，任何替身 provider 都不用关心 trace。
_TOOL_SINK: ContextVar[list[str] | None] = ContextVar("s2_tool_calls", default=None)


@contextmanager
def collect_tool_calls(sink: list[str]) -> Iterator[None]:
    """在 with 块内执行的 S2 工具调用都会把工具名写进 ``sink``。"""
    _TOOL_SINK.set(sink)
    try:
        yield
    finally:
        _TOOL_SINK.set(None)


class ToolRegistry(Protocol):
    """S2 provider 只依赖这层窄接口，测试可整体替换。"""

    def enabled(self) -> bool: ...

    def schema(self) -> list[dict[str, object]]: ...

    async def call(
        self, name: str, arguments: dict[str, object], auth_context: AuthContext
    ) -> str: ...


@dataclass(frozen=True)
class S2ToolRegistry:
    """读工具集合；未注入的工具不会出现在 schema 里，也不会被调用。"""

    medications: MedicationReader | None = None
    weather: WeatherTool | None = None
    media: MediaCatalog | None = None
    timeout_ms: int = 2000

    def enabled(self) -> bool:
        return any(tool is not None for tool in (self.medications, self.weather, self.media))

    def schema(self) -> list[dict[str, object]]:
        entries: list[dict[str, object]] = []
        if self.medications is not None:
            entries.append(
                _function(
                    TOOL_MEDICATIONS,
                    "查询当前长者本人今天需要服用的药名和用药时间。"
                    "问题涉及自己吃什么药、几点吃药时调用；不要凭常识回答。",
                    {"type": "object", "properties": {}},
                )
            )
        if self.weather is not None:
            entries.append(
                _function(
                    TOOL_WEATHER,
                    "查询社区所在地的天气；只在长者问天气、冷热、下雨时调用。",
                    {
                        "type": "object",
                        "properties": {
                            "location": {
                                "type": "string",
                                "description": "城市或社区名称，例如“社区”或“杭州”。",
                            }
                        },
                        "required": ["location"],
                    },
                )
            )
        if self.media is not None:
            entries.append(
                _function(
                    TOOL_MEDIA,
                    "在已授权的戏曲、老电影片库里检索可播放的节目；"
                    "只返回片名与类型，不会直接开始播放。",
                    {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "长者说的剧种、题材或片名关键词。",
                            }
                        },
                        "required": ["query"],
                    },
                )
            )
        return entries

    async def call(self, name: str, arguments: dict[str, object], auth_context: AuthContext) -> str:
        """执行一个工具并返回 JSON 字符串；失败只回错误码，不回内部原文。"""
        sink = _TOOL_SINK.get()
        if sink is not None:
            sink.append(name)
        try:
            payload = await self._dispatch(name, arguments, auth_context)
        except ToolError as error:
            logger.info("S2 tool %s rejected: %s", name, error.code)
            return _error(error.code)
        except Exception as error:
            logger.warning("S2 tool %s failed: %s", name, type(error).__name__)
            return _error("TOOL_FAILED")
        return json.dumps(payload, ensure_ascii=False)

    async def _dispatch(
        self, name: str, arguments: dict[str, object], auth_context: AuthContext
    ) -> dict[str, object]:
        if name == TOOL_MEDICATIONS:
            return await self._medications(auth_context)
        if name == TOOL_WEATHER:
            return await self._weather(
                _text_argument(arguments, "location", _MAX_LOCATION), auth_context
            )
        if name == TOOL_MEDIA:
            return await self._media_search(_text_argument(arguments, "query", _MAX_QUERY))
        raise ToolError("UNKNOWN_TOOL", "未知工具。")

    async def _medications(self, auth_context: AuthContext) -> dict[str, object]:
        if self.medications is None:
            raise ToolError("UNKNOWN_TOOL", "未注册用药工具。")
        if auth_context.elder_id is None:
            raise ToolError("FORBIDDEN", "当前身份无法查询用药计划。")
        items = await self._await(self.medications.list_active(auth_context))
        return {"medications": list(items), "count": len(items)}

    async def _weather(self, location: str, auth_context: AuthContext) -> dict[str, object]:
        if self.weather is None:
            raise ToolError("UNKNOWN_TOOL", "未注册天气工具。")
        # 天气是公共信息：查询本身不带任何长者标识，身份只用于工具侧鉴权。
        reading = await self._await(
            self.weather.read(WeatherQuery(location=location), auth_context)
        )
        return {"location": reading.location, "summary": reading.summary}

    async def _media_search(self, query: str) -> dict[str, object]:
        if self.media is None:
            raise ToolError("UNKNOWN_TOOL", "未注册片库工具。")
        choice = await self._await(self.media.resolve(query))
        if choice is None:
            return {"found": False}
        return {
            "found": True,
            "title": choice.title,
            "media_type": choice.media_type,
        }

    async def _await(self, awaitable: Awaitable[_T]) -> _T:
        """工具超时按 TOOL_TIMEOUT 收口，避免一条外部依赖拖死整轮对话。"""
        try:
            return await asyncio.wait_for(awaitable, self.timeout_ms / 1000)
        except TimeoutError:
            raise ToolError("TOOL_TIMEOUT", "工具调用超时。") from None


def _text_argument(arguments: dict[str, object], key: str, limit: int) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ToolError("INVALID_ARGUMENTS", "缺少必填参数。")
    return value.strip()[:limit]


def _function(name: str, description: str, parameters: dict[str, object]) -> dict[str, object]:
    return {
        "type": "function",
        "function": {"name": name, "description": description, "parameters": parameters},
    }


def _error(code: str) -> str:
    return json.dumps({"error": code}, ensure_ascii=False)
