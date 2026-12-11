"""可替换的 mock 分类器：确定性关键词规则，用于骨架联调与评测基线。"""

from __future__ import annotations

import logging
import time

from companion.security.guards import RuntimeContext
from companion.system_one.base import Decision, Intent, SystemOneClassifier
from companion.system_one.openai_compat import (
    EscalateAllClassifier,
    OpenAICompatibleSystemOne,
)

logger = logging.getLogger(__name__)

_REAL_PROVIDERS = frozenset({"chinese-jev", "laya"})

# 意图关键词表：命中即按确定意图直接路由，不调用大模型
_INTENT_KEYWORDS: dict[Intent, tuple[str, ...]] = {
    Intent.MEDICATION: ("药", "吃药", "用药", "吃药了吗"),
    Intent.OPERA: ("越剧", "听戏", "戏曲", "京剧", "黄梅戏"),
    Intent.MOVIE: ("电影", "看片", "老电影"),
    Intent.WEATHER: ("天气", "下雨", "气温"),
    Intent.HEALTH: ("血压", "睡眠", "睡得", "身体", "不舒服"),
    Intent.STANDBY: (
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
    ),
}

# 敏感意图：命中即告警，不送大模型
_SENSITIVE_KEYWORDS: tuple[str, ...] = (
    "跌倒",
    "摔了",
    "胸痛",
    "喘不上气",
    "不想活",
    "走失",
    "迷路",
    "救命",
)


class MockClassifier:
    def __init__(self, confidence_threshold: float = 0.85) -> None:
        self._threshold = confidence_threshold

    def classify(self, text: str, ctx: RuntimeContext | None = None) -> Decision:
        started = time.perf_counter()
        normalized = text.strip()

        is_sensitive = any(word in normalized for word in _SENSITIVE_KEYWORDS)

        matched: Intent | None = None
        for intent, keywords in _INTENT_KEYWORDS.items():
            if any(word in normalized for word in keywords):
                matched = intent
                break

        if is_sensitive:
            # 敏感意图优先：直接转护工，置信度给 1.0，不走升级
            confidence = 1.0
            needs_escalation = False
            intent = matched or Intent.OTHER
        elif matched is not None:
            confidence = 0.92
            needs_escalation = confidence < self._threshold
            intent = matched
        else:
            # 未命中 → 低置信度，升级 System 2 大模型
            confidence = 0.40
            needs_escalation = True
            intent = Intent.OTHER

        return Decision(
            intent=intent,
            confidence=confidence,
            is_sensitive=is_sensitive,
            needs_escalation=needs_escalation,
            privacy_constrained=bool(ctx and ctx.privacy_constrained),
            latency_ms=round((time.perf_counter() - started) * 1000, 3),
            model_version="mock-v0",
        )


def get_classifier(settings: object) -> SystemOneClassifier:
    """配置切换入口：mock 关键词表，或本地 OpenAI 兼容推理服务。"""
    provider = getattr(settings, "system_one_provider", "mock")
    threshold = getattr(settings, "system_one_confidence_threshold", 0.85)
    if provider == "mock":
        return MockClassifier(confidence_threshold=threshold)
    if provider in _REAL_PROVIDERS:
        base_url = str(getattr(settings, "system_one_base_url", "") or "")
        model = str(getattr(settings, "system_one_model", "") or "")
        if base_url and model:
            return OpenAICompatibleSystemOne(
                provider=provider,
                api_key=str(getattr(settings, "system_one_api_key", "") or ""),
                base_url=base_url,
                model=model,
                confidence_threshold=threshold,
                timeout_ms=int(getattr(settings, "system_one_timeout_ms", 200)),
            )
        # 配置不完整不伪造分类结果：降级为"全部升级 S2"，等配置补齐后重启
        logger.warning(
            "System One provider=%s 但 base_url/model 未配置，降级为全部升级 S2", provider
        )
        return EscalateAllClassifier()
    logger.warning("未知 System One provider=%s，降级为全部升级 S2", provider)
    return EscalateAllClassifier()
