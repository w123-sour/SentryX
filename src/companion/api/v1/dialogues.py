"""对话入口：ASR 文本 → System One 快决策 → 敏感告警 / 确定性路由 / 升级。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from companion.api.deps import get_classifier, get_his, get_runtime_context, require_scope
from companion.infra.adapters.base import HisAdapter
from companion.schemas.common import ApiResponse
from companion.schemas.dialogue import DialogueRequest, DialogueResponse
from companion.security.auth import TokenPayload
from companion.security.guards import RuntimeContext, assert_thread_access, tool_elder_id
from companion.security.rbac import Action
from companion.system_one.base import Intent, SystemOneClassifier

router = APIRouter(prefix="/dialogues", tags=["dialogues"])


def _reply(intent: Intent, needs_escalation: bool) -> str:
    # 不做医疗诊断：异常值只说建议问医生
    if needs_escalation:
        return "这个问题我需要想一下，稍后再回答您好吗？"
    return {
        Intent.MEDICATION: "我帮您查一下用药计划。",
        Intent.OPERA: "好的，我给您找一段戏。",
        Intent.MOVIE: "好的，我给您放一部老电影。",
        Intent.WEATHER: "我帮您看看今天的天气。",
        Intent.HEALTH: "我来问您几个健康问题，我们慢慢说。",
        Intent.CHAT: "我在呢，您慢慢说。",
        Intent.OTHER: "我在呢，您慢慢说。",
    }[intent]


@router.post("", response_model=ApiResponse[DialogueResponse])
async def create_dialogue(
    payload: DialogueRequest,
    ctx: RuntimeContext = Depends(get_runtime_context),
    classifier: SystemOneClassifier = Depends(get_classifier),
    his: HisAdapter = Depends(get_his),
    _: TokenPayload = Depends(require_scope(Action.PERSONAL_DIALOGUE)),
) -> ApiResponse[DialogueResponse]:
    if payload.thread_id:
        assert_thread_access(ctx, payload.thread_id)

    decision = classifier.classify(payload.text, ctx)
    work_order_id: str | None = None
    if decision.is_sensitive:
        # 敏感意图直接转护工告警，不送大模型；elder_id 只从 runtime 取
        work_order_id = his.create_work_order(
            elder_id=tool_elder_id(ctx),
            order_type="sensitive_alert",
            detail=payload.text[:200],
        )

    return ApiResponse(
        data=DialogueResponse(
            intent=decision.intent,
            confidence=decision.confidence,
            is_sensitive=decision.is_sensitive,
            needs_escalation=decision.needs_escalation,
            privacy_constrained=decision.privacy_constrained,
            latency_ms=decision.latency_ms,
            work_order_id=work_order_id,
            reply="我已经通知护工来帮您，您先休息。"
            if decision.is_sensitive
            else _reply(decision.intent, decision.needs_escalation),
        )
    )
