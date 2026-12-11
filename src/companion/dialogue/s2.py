"""System 2 boundary: fail-closed fakes plus one real OpenAI-compatible provider."""

from __future__ import annotations

import logging
from typing import Protocol

import httpx

from companion.contracts.ports import AuthContext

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
)


class S2Responder(Protocol):
    async def respond(self, text: str, auth_context: AuthContext) -> str | None: ...


class UnavailableS2:
    async def respond(self, text: str, auth_context: AuthContext) -> str | None:
        return None


class StaticS2:
    def __init__(self, reply: str = "我在听，您慢慢说。") -> None:
        self._reply = reply

    async def respond(self, text: str, auth_context: AuthContext) -> str | None:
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
        self._transport = transport

    async def respond(self, text: str, auth_context: AuthContext) -> str | None:
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": text},
            ],
            "temperature": 0.7,
            "max_tokens": 512,
            "stream": False,
        }
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout_seconds, transport=self._transport
            ) as client:
                response = await client.post(
                    self._url,
                    json=payload,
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
