"""System 2 boundary: fail-closed fakes plus one real OpenAI-compatible provider."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx

from companion.contracts.ports import AuthContext
from companion.dialogue.s2_tools import ToolRegistry


@dataclass(frozen=True)
class ConversationTurn:
    """多轮上下文的一问一答；只含文本，不含任何身份字段。

    turn_id 仅用于播放回执截断定位（半双工裁决），不出网、不进 prompt。
    """

    user: str
    assistant: str
    turn_id: str | None = None


logger = logging.getLogger(__name__)

# 固定系统提示：不携带任何长者身份字段，也不做诊断或急救承诺。
# 数字播报硬约束（TTS 出网脱敏层做兜底）：
# - 健康数值（血压、体温、血糖、心率…）完整播报，长者要听清
# - 用药剂量（mg、片、粒、ml…）不说，只说药名和时间，剂量问护士
# - 身份/联系信息（手机号、住院年份、身份证…）绝对不提及
SYSTEM_PROMPT = (
    "你是养老社区里的数字人陪伴助手，说话简短、温和，适合长者听。"
    "不做医疗诊断，不承诺紧急救助；遇到身体不适或危险，提醒联系工作人员或医生。"
    "【数字播报硬约束】"
    "健康采集时完整播报长者自报的数值，比如'血压一百七十八比一百零五'。"
    "用药提醒时只说药名和时间，不说任何剂量数值，比如只说'该吃降压药啦'，"
    "不要说具体多少毫克、几片、几粒、几毫升，剂量让长者问护士。"
    "绝对不要提及手机号、身份证、住院年份等身份联系信息。"
    "结合前文对话回答，保持称呼和话题连贯；记不清时可请长者再说一遍。"
)
# 接入工具循环时追加：先把"查"的动作交给工具，避免模型凭印象编造用药时间或天气。
TOOL_GUIDANCE = (
    "需要知道这位长者本人的用药时间，或需要确认天气、可播放节目时，先调用提供的工具，"
    "不要凭记忆或常识编造；工具返回错误时如实说明，不要猜。"
)


class S2Responder(Protocol):
    async def respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> str | None: ...


class UnavailableS2:
    async def respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> str | None:
        return None


class StaticS2:
    def __init__(self, reply: str = "我在听，您慢慢说。") -> None:
        self._reply = reply

    async def respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> str | None:
        return self._reply


class OpenAICompatibleS2:
    """Call ``{base_url}/chat/completions`` and return playable text or ``None``.

    Only the final user text and a fixed system prompt leave the process; elder
    identifiers are never included. Every transport/protocol failure is a safe
    ``None`` so the dialogue port can answer with UX-04.

    注入 ``tools`` 时走 function calling 循环：模型可读用药、天气、片库，
    但调用次数受 ``max_tool_calls`` 约束，重复调用不再执行，预算耗尽后
    去掉 tools 做一次收口回答，绝不让模型无限自转。
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout_ms: int = 1500,
        thinking: str = "",
        transport: httpx.AsyncBaseTransport | None = None,
        tools: ToolRegistry | None = None,
        max_tool_calls: int = 8,
    ) -> None:
        if not api_key or not base_url.strip() or not model.strip():
            raise ValueError("S2 api_key/base_url/model 不能为空")
        if timeout_ms <= 0:
            raise ValueError("timeout_ms 必须大于 0")
        if max_tool_calls < 1:
            raise ValueError("max_tool_calls 必须大于 0")
        self._api_key = api_key
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._model = model
        self._timeout_seconds = timeout_ms / 1000
        self._thinking = thinking
        self._transport = transport
        self._tools = tools
        self._max_tool_calls = max_tool_calls

    @staticmethod
    def _messages(
        text: str, history: Sequence[ConversationTurn] = (), *, with_tools: bool = False
    ) -> list[dict[str, object]]:
        # 多轮上下文只拼 user/assistant 文本；elder_id、device_id、trace_id 一律不出网。
        system = SYSTEM_PROMPT + (TOOL_GUIDANCE if with_tools else "")
        messages: list[dict[str, object]] = [{"role": "system", "content": system}]
        for turn in history:
            messages.append({"role": "user", "content": turn.user})
            messages.append({"role": "assistant", "content": turn.assistant})
        messages.append({"role": "user", "content": text})
        return messages

    def _payload(
        self,
        messages: list[dict[str, object]],
        *,
        stream: bool,
        tools: list[dict[str, object]] | None = None,
    ) -> dict[str, object]:
        payload: dict[str, object] = {
            "model": self._model,
            "messages": messages,
            "temperature": 0.7,
            "max_tokens": 512,
            "stream": stream,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        # 思考模式仅在显式配置时透传（豆包等；空值不带字段，避免其他供应商报未知参数）
        if self._thinking:
            payload["thinking"] = {"type": self._thinking}
        return payload

    async def respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> str | None:
        if self._tools is None or not self._tools.enabled():
            return await self._complete(text, history)
        return await self._respond_with_tools(text, auth_context, history)

    async def _complete(self, text: str, history: Sequence[ConversationTurn]) -> str | None:
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds, transport=self._transport
            ) as client:
                response = await client.post(
                    self._url,
                    json=self._payload(self._messages(text, history), stream=False),
                    headers={"Authorization": f"Bearer {self._api_key}"},
                )
                response.raise_for_status()
                data = response.json()
            content = data["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                return None
            return content.strip() or None
        except Exception as error:
            # 只记录异常类型，不记录输入文本、Key 或响应体。
            logger.warning("S2 provider failure: %s", type(error).__name__)
            return None

    async def _respond_with_tools(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn],
    ) -> str | None:
        messages = self._messages(text, history, with_tools=True)
        schemas = self._tools.schema() if self._tools is not None else []
        used = 0
        seen: set[str] = set()
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds, transport=self._transport
            ) as client:
                # 每轮至少消耗一次工具额度或被判重复；再加两轮收口，防止模型自转。
                for _ in range(self._max_tool_calls + 2):
                    offer_tools = used < self._max_tool_calls
                    response = await client.post(
                        self._url,
                        json=self._payload(
                            messages, stream=False, tools=schemas if offer_tools else None
                        ),
                        headers={"Authorization": f"Bearer {self._api_key}"},
                    )
                    response.raise_for_status()
                    message = _response_message(response.json())
                    if message is None:
                        return None
                    calls = message.get("tool_calls")
                    if not isinstance(calls, list) or not calls:
                        content = message.get("content")
                        if not isinstance(content, str):
                            return None
                        return content.strip() or None

                    messages.append(
                        {
                            "role": "assistant",
                            "content": message.get("content") or "",
                            "tool_calls": calls,
                        }
                    )
                    for call in calls:
                        name, arguments = _parse_call(call)
                        result = await self._run_call(
                            name, arguments, auth_context, used=used, seen=seen
                        )
                        if result.consumed:
                            used += 1
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": _call_id(call),
                                "content": result.content,
                            }
                        )
            return None
        except Exception as error:
            logger.warning("S2 provider tool-loop failure: %s", type(error).__name__)
            return None

    async def _run_call(
        self,
        name: str | None,
        arguments: dict[str, object],
        auth_context: AuthContext,
        *,
        used: int,
        seen: set[str],
    ) -> _CallResult:
        if name is None:
            return _CallResult(_error("INVALID_ARGUMENTS"), consumed=False)
        if used >= self._max_tool_calls:
            return _CallResult(_error("TOOL_BUDGET_EXHAUSTED"), consumed=False)
        signature = f"{name}:{_canonical(arguments)}"
        if signature in seen:
            return _CallResult(_error("DUPLICATE_CALL"), consumed=False)
        seen.add(signature)
        assert self._tools is not None
        return _CallResult(await self._tools.call(name, arguments, auth_context), consumed=True)

    async def stream_respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> AsyncIterator[str]:
        """按 ``data: {...}`` 增量帧逐段产出回复文本。

        接入工具循环时无法边调工具边稳定流式，本方法退化为一次完整生成后
        整段产出，pad 的 SSE 协议不变。传输或协议失败只记异常类型后结束迭代。
        """
        if self._tools is not None and self._tools.enabled():
            reply = await self.respond(text, auth_context, history)
            if reply:
                yield reply
            return
        try:
            async with (
                httpx.AsyncClient(
                    timeout=self._timeout_seconds, transport=self._transport
                ) as client,
                client.stream(
                    "POST",
                    self._url,
                    json=self._payload(self._messages(text, history), stream=True),
                    headers={"Authorization": f"Bearer {self._api_key}"},
                ) as response,
            ):
                response.raise_for_status()
                async for line in response.aiter_lines():
                    piece = _delta_text(line)
                    if piece:
                        yield piece
        except Exception as error:
            logger.warning("S2 provider stream failure: %s", type(error).__name__)
            return


@dataclass(frozen=True)
class _CallResult:
    content: str
    consumed: bool


def _response_message(data: object) -> dict[str, object] | None:
    if not isinstance(data, dict):
        return None
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    return message if isinstance(message, dict) else None


def _parse_call(call: object) -> tuple[str | None, dict[str, object]]:
    """宽松解析 tool_call：参数既可能是 JSON 字符串，也可能是已解析对象。"""
    if not isinstance(call, dict):
        return None, {}
    function = call.get("function")
    if not isinstance(function, dict):
        return None, {}
    name = function.get("name")
    if not isinstance(name, str) or not name:
        return None, {}
    raw = function.get("arguments")
    if raw is None:
        return name, {}
    if isinstance(raw, dict):
        return name, raw
    if not isinstance(raw, str):
        return None, {}
    try:
        parsed = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        return None, {}
    return (name, parsed) if isinstance(parsed, dict) else (None, {})


def _call_id(call: object) -> str:
    if isinstance(call, dict):
        call_id = call.get("id")
        if isinstance(call_id, str):
            return call_id
    return ""


def _canonical(arguments: dict[str, object]) -> str:
    return json.dumps(arguments, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _error(code: str) -> str:
    return json.dumps({"error": code}, ensure_ascii=False)


def _delta_text(line: str) -> str | None:
    """解析一行 SSE 增量帧；非 data 行、[DONE]、空增量一律返回 None。"""
    if not line.startswith("data:"):
        return None
    raw = line[len("data:") :].strip()
    if not raw or raw == "[DONE]":
        return None
    try:
        chunk = json.loads(raw)
    except json.JSONDecodeError:
        return None
    choices = chunk.get("choices") if isinstance(chunk, dict) else None
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    delta = first.get("delta") or {}
    content = delta.get("content") if isinstance(delta, dict) else None
    return content if isinstance(content, str) and content else None
