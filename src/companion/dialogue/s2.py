"""System 2 boundary: fail-closed fakes plus one real OpenAI-compatible provider."""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Protocol

import httpx

from companion.contracts.ports import AuthContext


@dataclass(frozen=True)
class ConversationTurn:
    """多轮上下文的一问一答；只含文本，不含任何身份字段。"""

    user: str
    assistant: str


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
    ) -> None:
        if not api_key or not base_url.strip() or not model.strip():
            raise ValueError("S2 api_key/base_url/model 不能为空")
        if timeout_ms <= 0:
            raise ValueError("timeout_ms 必须大于 0")
        self._api_key = api_key
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._model = model
        self._timeout_seconds = timeout_ms / 1000
        self._thinking = thinking
        self._transport = transport

    def _payload(
        self, text: str, *, stream: bool, history: Sequence[ConversationTurn] = ()
    ) -> dict[str, object]:
        # 多轮上下文只拼 user/assistant 文本；elder_id、device_id、trace_id 一律不出网。
        messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]
        for turn in history:
            messages.append({"role": "user", "content": turn.user})
            messages.append({"role": "assistant", "content": turn.assistant})
        messages.append({"role": "user", "content": text})
        payload: dict[str, object] = {
            "model": self._model,
            "messages": messages,
            "temperature": 0.7,
            "max_tokens": 512,
            "stream": stream,
        }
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
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds, transport=self._transport
            ) as client:
                response = await client.post(
                    self._url,
                    json=self._payload(text, stream=False, history=history),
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

    async def stream_respond(
        self,
        text: str,
        auth_context: AuthContext,
        history: Sequence[ConversationTurn] = (),
    ) -> AsyncIterator[str]:
        """按 ``data: {...}`` 增量帧逐段产出回复文本。

        传输或协议失败只记异常类型后结束迭代；调用方按"已产出多少"决定
        继续使用部分回复还是回退 UX-04，不在这里编造内容。
        """
        try:
            async with (
                httpx.AsyncClient(
                    timeout=self._timeout_seconds, transport=self._transport
                ) as client,
                client.stream(
                    "POST",
                    self._url,
                    json=self._payload(text, stream=True, history=history),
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
