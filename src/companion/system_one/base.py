"""System One 快决策层抽象：一次返回意图、敏感、升级、隐私四个判断。"""

from __future__ import annotations

from enum import Enum
from typing import Protocol

from pydantic import BaseModel, Field

from companion.security.guards import RuntimeContext


class Intent(str, Enum):
    CHAT = "闲聊"
    MEDICATION = "用药查询"
    OPERA = "听戏"
    MOVIE = "看电影"
    WEATHER = "天气"
    HEALTH = "健康采集"
    STANDBY = "待机"
    OTHER = "其他"


class Decision(BaseModel):
    intent: Intent
    confidence: float = Field(ge=0.0, le=1.0)
    is_sensitive: bool = False  # 急症/跌倒/情绪危机/走失 → 直接告警，不送大模型
    needs_escalation: bool = False  # 置信度 < 阈值 → 升级 System 2
    privacy_constrained: bool = False  # 双人间收敛隐私
    latency_ms: float = 0.0
    model_version: str = "mock-v0"


class SystemOneClassifier(Protocol):
    def classify(self, text: str, ctx: RuntimeContext | None = None) -> Decision: ...
