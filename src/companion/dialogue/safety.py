"""Deterministic safety gate: runs before rules, S1, and S2.

Sensitive symptoms and unverified personal requests must never reach S2 or a
tool that could widen their scope.
"""

from __future__ import annotations

from dataclasses import dataclass

from companion.contracts.ports import AuthContext
from companion.dialogue.api import Route
from companion.dialogue.tools import WorkOrderKind

SYMPTOM_KEYWORDS: tuple[str, ...] = (
    "跌倒",
    "摔倒",
    "摔了",
    "胸痛",
    "胸口疼",
    "喘不上气",
    "呼吸困难",
    "不想活",
    "自杀",
    "走失",
    "迷路",
    "救命",
    "昏迷",
    "出血不止",
)

PERSONAL_KEYWORDS: tuple[str, ...] = (
    "药",
    "吃药",
    "用药",
    "血压",
    "血糖",
    "健康记录",
    "病历",
    "偏好",
    "家属",
    "女儿",
    "儿子",
    "报告",
    "提醒",
)

SYMPTOM_REPLY = "我已经通知工作人员，请先不要移动，工作人员马上来看您。"
IDENTITY_REPLY = "我还没确认您的身份，可以先帮您查天气。要查看个人信息，请联系护工确认。"


@dataclass(frozen=True)
class SafetyVerdict:
    rule_id: str
    reply_text: str
    ux_code: str | None
    work_order_kind: WorkOrderKind | None = None
    route: Route = "handoff"
    personal_data_used: bool = False


class SafetyGate:
    """Pure, deterministic, and independent of S1 availability."""

    def evaluate(self, text: str, actor: AuthContext) -> SafetyVerdict | None:
        normalized = text.strip()
        if any(keyword in normalized for keyword in SYMPTOM_KEYWORDS):
            return SafetyVerdict(
                rule_id="safety.symptom",
                reply_text=SYMPTOM_REPLY,
                ux_code="UX-09",
                work_order_kind="sensitive_event",
            )
        if actor.identity_mode == "generic" and any(
            keyword in normalized for keyword in PERSONAL_KEYWORDS
        ):
            return SafetyVerdict(
                rule_id="safety.identity",
                reply_text=IDENTITY_REPLY,
                ux_code="UX-03",
            )
        return None
