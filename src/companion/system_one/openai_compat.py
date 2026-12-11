"""本地 OpenAI 兼容推理服务上的 System One 分类器。

Chinese-Jev / Laya 等小模型用 vLLM / Ollama / llama.cpp 的 OpenAI 兼容端点
起本地服务后，由本类在 200ms 预算内同步调用 ``/chat/completions`` 并解析
意图、敏感、升级、隐私四个判断。模型返回不符合约定时抛异常，由
``SystemOneAdapter`` 统一转成 ``unavailable``，继续走规则/S2 的既有回退。
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from companion.security.guards import RuntimeContext
from companion.system_one.base import Decision, Intent

# 只做分类，不携带任何长者身份字段；要求单行 JSON，避免本地小模型输出寒暄
SYSTEM_ONE_PROMPT = (
    "你是养老陪伴系统的快决策分类器，只输出一个 JSON 对象，不要解释、不要 Markdown。\n"
    "字段：intent、confidence、is_sensitive、needs_escalation、privacy_constrained。\n"
    "intent 只能是：闲聊、用药查询、听戏、看电影、天气、健康采集、待机、其他。\n"
    "confidence 为 0 到 1 的小数。\n"
    "is_sensitive：是否涉及急症、跌倒、情绪低落或绝望、走失。\n"
    "needs_escalation：是否需要更深入的大模型回答。\n"
    "privacy_constrained：是否涉及不适合在双人间外放的个人隐私话题。"
)

_INTENT_ALIASES: dict[str, Intent] = {
    "闲聊": Intent.CHAT,
    "聊天": Intent.CHAT,
    "chat": Intent.CHAT,
    "用药查询": Intent.MEDICATION,
    "用药": Intent.MEDICATION,
    "吃药": Intent.MEDICATION,
    "medication": Intent.MEDICATION,
    "听戏": Intent.OPERA,
    "戏曲": Intent.OPERA,
    "opera": Intent.OPERA,
    "看电影": Intent.MOVIE,
    "电影": Intent.MOVIE,
    "movie": Intent.MOVIE,
    "天气": Intent.WEATHER,
    "weather": Intent.WEATHER,
    "健康采集": Intent.HEALTH,
    "健康": Intent.HEALTH,
    "health": Intent.HEALTH,
    "待机": Intent.STANDBY,
    "关闭": Intent.STANDBY,
    "standby": Intent.STANDBY,
    "其他": Intent.OTHER,
    "other": Intent.OTHER,
}


class _RawDecision(BaseModel):
    """模型输出的宽松校验：只认约定字段，多余字段忽略。"""

    model_config = ConfigDict(extra="ignore")

    intent: str
    confidence: float = Field(ge=0.0, le=1.0)
    is_sensitive: bool = False
    needs_escalation: bool = False
    privacy_constrained: bool = False


class OpenAICompatibleSystemOne:
    """同步调用本地 ``{base_url}/chat/completions`` 的分类器。"""

    def __init__(
        self,
        *,
        provider: str,
        base_url: str,
        model: str,
        api_key: str = "",
        confidence_threshold: float = 0.85,
        timeout_ms: int = 200,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not base_url.strip() or not model.strip():
            raise ValueError("S1 base_url/model 不能为空")
        if timeout_ms <= 0:
            raise ValueError("S1 timeout_ms 必须大于 0")
        self._provider = provider
        self._url = f"{base_url.rstrip('/')}/chat/completions"
        self._model = model
        self._api_key = api_key
        self._threshold = confidence_threshold
        self._timeout_seconds = timeout_ms / 1000
        self._transport = transport

    def classify(self, text: str, ctx: RuntimeContext | None = None) -> Decision:
        started = time.perf_counter()
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": SYSTEM_ONE_PROMPT},
                {"role": "user", "content": text},
            ],
            "temperature": 0,
            "max_tokens": 128,
            "stream": False,
        }
        with httpx.Client(timeout=self._timeout_seconds, transport=self._transport) as client:
            response = client.post(self._url, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()

        raw = _parse_decision(data)
        return Decision(
            intent=_to_intent(raw.intent),
            confidence=raw.confidence,
            is_sensitive=raw.is_sensitive,
            # 阈值策略由代码兜底：模型说不用升级但置信度不够，也必须升级
            needs_escalation=raw.needs_escalation or raw.confidence < self._threshold,
            privacy_constrained=raw.privacy_constrained,
            latency_ms=round((time.perf_counter() - started) * 1000, 3),
            model_version=f"{self._provider}:{self._model}",
        )


class EscalateAllClassifier:
    """S1 配置不完整时的降级：不猜意图，全部交 S2。"""

    def classify(self, text: str, ctx: RuntimeContext | None = None) -> Decision:
        return Decision(
            intent=Intent.OTHER,
            confidence=0.0,
            is_sensitive=False,
            needs_escalation=True,
            privacy_constrained=bool(ctx and ctx.privacy_constrained),
            latency_ms=0.0,
            model_version="s1-unconfigured",
        )


def _parse_decision(data: Any) -> _RawDecision:
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices:
        raise ValueError("S1 response missing choices")
    first = choices[0]
    message = first.get("message") if isinstance(first, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise ValueError("S1 response missing content")
    return _RawDecision.model_validate(_extract_json_object(content))


def _extract_json_object(content: str) -> dict[str, Any]:
    """容忍 ```json 围栏与前后寒暄，只取第一个完整 JSON 对象。"""
    start = content.find("{")
    end = content.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("S1 response is not JSON")
    try:
        parsed = json.loads(content[start : end + 1])
    except json.JSONDecodeError as error:
        raise ValueError("S1 response JSON invalid") from error
    if not isinstance(parsed, dict):
        raise ValueError("S1 response JSON must be an object")
    return parsed


def _to_intent(value: str) -> Intent:
    key = value.strip().lower()
    intent = _INTENT_ALIASES.get(key)
    if intent is None:
        raise ValueError(f"unknown intent: {value!r}")
    return intent
