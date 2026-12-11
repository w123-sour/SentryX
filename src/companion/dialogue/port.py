"""Day02 dialogue orchestrator: safety -> rules -> S1 -> S2 -> fallback."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import uuid4

from companion.contracts.ports import AuthContext
from companion.dialogue.api import DialogueEvent, DialogueIn, DialogueOut
from companion.dialogue.rules import UX_04, UX_08, RuleEngine
from companion.dialogue.s1 import S1Decision
from companion.dialogue.s1_adapter import SystemOneAdapter
from companion.dialogue.s2 import S2Responder
from companion.dialogue.safety import IDENTITY_REPLY, SYMPTOM_REPLY, SafetyGate, SafetyVerdict
from companion.dialogue.tools import ToolError, WorkOrderRequest, WorkOrderTool
from companion.dialogue.trace import TraceRecord, TraceSink
from companion.platform.http import ContractError
from companion.system_one.base import Intent, SystemOneClassifier


class ThreadRegistry:
    """In-memory ownership check; Day03 replaces it with a durable session store."""

    def __init__(self) -> None:
        self._owners: dict[str, str] = {}

    def claim(self, thread_id: str, owner: str) -> None:
        existing = self._owners.get(thread_id)
        if existing is None:
            self._owners[thread_id] = owner
            return
        if existing != owner:
            raise ContractError(403, "FORBIDDEN", "会话不属于当前身份。")


@dataclass(frozen=True)
class _CachedTurn:
    outcome: DialogueOut
    payload: tuple[str, str, str]


@dataclass(frozen=True)
class _S2Pending:
    """路由已判定需要升级 System 2；由调用方决定流式或整段生成。"""


_S2_PENDING = _S2Pending()
_Routed = DialogueOut | _S2Pending


class DialoguePort:
    """Implements DomainPort for ``create_dialogue``.

    Day02 deliberately uses fakes for S1/S2 and tools; the public contract and
    the routing order are real.
    """

    def __init__(
        self,
        *,
        classifier: SystemOneClassifier | None = None,
        s1: SystemOneAdapter | None = None,
        safety: SafetyGate,
        rules: RuleEngine,
        s2: S2Responder,
        traces: TraceSink,
        work_orders: WorkOrderTool,
        threads: ThreadRegistry | None = None,
    ) -> None:
        if s1 is None and classifier is None:
            raise ValueError("必须提供 classifier 或 s1")
        self._s1 = s1 or SystemOneAdapter(classifier)  # type: ignore[arg-type]
        self._safety = safety
        self._rules = rules
        self._s2 = s2
        self._traces = traces
        self._work_orders = work_orders
        self._threads = threads or ThreadRegistry()
        self._cache: dict[tuple[str, str], _CachedTurn] = {}

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        if operation != "create_dialogue":
            raise ContractError(400, "UNKNOWN_OPERATION", "未知的对话操作。")
        body = arguments.get("body")
        if not isinstance(body, DialogueIn):
            raise ContractError(422, "VALIDATION_ERROR", "对话请求无效。")

        owner = actor.elder_id or actor.actor_id
        self._threads.claim(body.thread_id, owner)
        key = (owner, body.request_id)
        payload = (body.text, body.thread_id, body.turn_id)
        cached = self._cache.get(key)
        if cached is not None:
            if cached.payload != payload:
                raise ContractError(
                    409, "IDEMPOTENCY_CONFLICT", "同一 request_id 的请求内容不一致。"
                )
            return cached.outcome

        started = time.perf_counter()
        trace = TraceRecord(
            # 平台层 http.py endpoint 统一注入 arguments["trace_id"]（请求级 uuid），
            # 直接调 execute() 的测试路径 arguments 里没有，fallback 自己生成
            trace_id=str(arguments.get("trace_id") or uuid4().hex),
            request_id=body.request_id,
            thread_id=body.thread_id,
            turn_id=body.turn_id,
            elder_id=actor.elder_id,
        )
        routed = await self._route(body, actor, trace)
        outcome = (
            await self._s2_outcome(body, actor, trace) if isinstance(routed, _S2Pending) else routed
        )
        trace.latency_ms = round((time.perf_counter() - started) * 1000, 3)
        self._traces.record(trace)
        self._cache[key] = _CachedTurn(outcome=outcome, payload=payload)
        return outcome

    async def stream(
        self, body: DialogueIn, actor: AuthContext, *, trace_id: str | None = None
    ) -> AsyncIterator[DialogueEvent]:
        """SSE 增量流：路由/幂等/trace/缓存与 execute() 一致，仅 S2 按 token 下发。

        S1/规则/安全阶段是确定性结果，整段作为一个 delta；
        S2 走 provider 的 stream_respond 逐段下发。provider 不支持流式时
        退回 _s2_outcome，行为与 POST /dialogues 完全一致。
        """

        owner = actor.elder_id or actor.actor_id
        self._threads.claim(body.thread_id, owner)
        key = (owner, body.request_id)
        payload = (body.text, body.thread_id, body.turn_id)
        cached = self._cache.get(key)
        if cached is not None:
            if cached.payload != payload:
                raise ContractError(
                    409, "IDEMPOTENCY_CONFLICT", "同一 request_id 的请求内容不一致。"
                )
            yield DialogueEvent("done", cached.outcome.model_dump(mode="json"))
            return

        started = time.perf_counter()
        trace = TraceRecord(
            trace_id=trace_id or uuid4().hex,
            request_id=body.request_id,
            thread_id=body.thread_id,
            turn_id=body.turn_id,
            elder_id=actor.elder_id,
        )
        routed = await self._route(body, actor, trace)
        outcome: DialogueOut
        if not isinstance(routed, _S2Pending):
            outcome = routed
            yield DialogueEvent("delta", {"text": outcome.reply_text})
        else:
            stream_respond = getattr(self._s2, "stream_respond", None)
            if stream_respond is None:
                outcome = await self._s2_outcome(body, actor, trace)
                yield DialogueEvent("delta", {"text": outcome.reply_text})
            else:
                trace.stage = "s2"
                trace.escalated_to_s2 = True
                trace.s2_called = True
                s2_started = time.perf_counter()
                pieces: list[str] = []
                first_text_ms: float | None = None
                async for piece in stream_respond(body.text, actor):
                    if not piece:
                        continue
                    if first_text_ms is None:
                        first_text_ms = round((time.perf_counter() - s2_started) * 1000, 3)
                    pieces.append(piece)
                    yield DialogueEvent("delta", {"text": piece})
                reply = "".join(pieces).strip()
                trace.s2_elapsed_ms = round((time.perf_counter() - s2_started) * 1000, 3)
                if reply:
                    trace.route = "agent"
                    trace.ux_code = None
                    trace.s2_first_text_ms = first_text_ms or trace.s2_elapsed_ms
                    outcome = DialogueOut(
                        reply_text=reply, route="agent", needs_clarification=False
                    )
                else:
                    trace.route = "fallback"
                    trace.ux_code = "UX-04"
                    outcome = DialogueOut(
                        reply_text=UX_04, route="fallback", needs_clarification=False
                    )
                    yield DialogueEvent("delta", {"text": UX_04})

        trace.latency_ms = round((time.perf_counter() - started) * 1000, 3)
        self._traces.record(trace)
        self._cache[key] = _CachedTurn(outcome=outcome, payload=payload)
        yield DialogueEvent("done", outcome.model_dump(mode="json"))

    async def _route(self, body: DialogueIn, actor: AuthContext, trace: TraceRecord) -> _Routed:
        verdict = self._safety.evaluate(body.text, actor)
        if verdict is not None:
            return await self._safety_outcome(body, actor, trace, verdict)

        rule = await self._rules.evaluate(body.text, actor, body.turn_id)
        if rule is not None:
            trace.stage = "clarify" if rule.route == "clarify" else "rule"
            trace.route = rule.route
            trace.rule_id = rule.rule_id
            trace.tool_calls = list(rule.tool_calls)
            trace.work_order_created = rule.work_order_created
            trace.ux_code = rule.ux_code
            trace.personal_data_used = rule.personal_data_used
            return DialogueOut(
                reply_text=rule.reply_text,
                route=rule.route,
                needs_clarification=rule.needs_clarification,
                client_action=rule.client_action,
            )

        return await self._s1_then_s2(body, actor, trace)

    async def _safety_outcome(
        self,
        body: DialogueIn,
        actor: AuthContext,
        trace: TraceRecord,
        verdict: SafetyVerdict,
    ) -> DialogueOut:
        trace.stage = "safety"
        trace.route = "handoff"
        trace.rule_id = verdict.rule_id
        trace.ux_code = verdict.ux_code
        trace.personal_data_used = verdict.personal_data_used
        if verdict.work_order_kind is None:
            return DialogueOut(
                reply_text=verdict.reply_text, route="handoff", needs_clarification=False
            )

        trace.tool_calls = ["care.work_order.create"]
        request = WorkOrderRequest(
            kind=verdict.work_order_kind, source_event_id=body.turn_id, detail=body.text
        )
        try:
            await self._work_orders.create(request, actor)
        except ToolError:
            trace.ux_code = "UX-08"
            return DialogueOut(reply_text=UX_08, route="handoff", needs_clarification=False)
        trace.work_order_created = True
        trace.ux_code = "UX-09"
        return DialogueOut(
            reply_text=verdict.reply_text, route="handoff", needs_clarification=False
        )

    async def _s1_then_s2(
        self, body: DialogueIn, actor: AuthContext, trace: TraceRecord
    ) -> _Routed:
        decision = await self._s1.classify(body.text, actor)
        trace.s1_status = decision.status
        trace.s1_elapsed_ms = decision.elapsed_ms
        trace.s1_needs_escalation = decision.needs_escalation
        trace.s1_needs_clarification = decision.needs_clarification
        trace.model_version = decision.model_version

        if decision.status == "ok":
            assert decision.intent is not None
            assert decision.confidence is not None
            trace.s1_intent = decision.intent.value
            trace.s1_confidence = decision.confidence

            if decision.is_sensitive:
                return await self._s1_sensitive(body, actor, trace)
            if actor.identity_mode == "generic" and decision.intent in {
                Intent.MEDICATION,
                Intent.HEALTH,
            }:
                trace.stage = "safety"
                trace.route = "handoff"
                trace.rule_id = "safety.identity"
                trace.ux_code = "UX-03"
                return DialogueOut(
                    reply_text=IDENTITY_REPLY, route="handoff", needs_clarification=False
                )
            if decision.needs_clarification:
                return self._s1_clarify(decision.intent, trace)
            if not decision.needs_escalation and self._is_direct_intent(decision.intent):
                return await self._s1_direct(body, actor, trace, decision)

        return _S2_PENDING

    async def _s1_direct(
        self,
        body: DialogueIn,
        actor: AuthContext,
        trace: TraceRecord,
        decision: S1Decision,
    ) -> _Routed:
        assert decision.intent is not None
        rule = await self._rules.direct_by_intent(decision.intent, body.text, actor, body.turn_id)
        if rule is None:
            return _S2_PENDING

        if rule.route == "clarify":
            trace.stage = "clarify"
            trace.route = "clarify"
            trace.rule_id = rule.rule_id
            trace.clarify_reason = "media.missing_genre"
            return DialogueOut(
                reply_text=rule.reply_text,
                route="clarify",
                needs_clarification=True,
            )

        trace.stage = "s1"
        trace.route = rule.route
        trace.rule_id = rule.rule_id
        trace.tool_calls = list(rule.tool_calls)
        trace.work_order_created = rule.work_order_created
        trace.ux_code = rule.ux_code
        trace.personal_data_used = rule.personal_data_used
        return DialogueOut(
            reply_text=rule.reply_text,
            route=rule.route,
            needs_clarification=rule.needs_clarification,
            client_action=rule.client_action,
        )

    def _s1_clarify(self, intent: Intent, trace: TraceRecord) -> DialogueOut:
        trace.stage = "clarify"
        trace.route = "clarify"
        trace.clarify_reason = "s1.needs_clarification"
        if intent in {Intent.OPERA, Intent.MOVIE}:
            reply = "您想听什么剧种，或者想看什么电影？"
        else:
            reply = "您能说得再具体一点吗？"
        return DialogueOut(reply_text=reply, route="clarify", needs_clarification=True)

    @staticmethod
    def _is_direct_intent(intent: Intent) -> bool:
        return intent in {
            Intent.WEATHER,
            Intent.OPERA,
            Intent.MOVIE,
            Intent.MEDICATION,
            Intent.STANDBY,
        }

    async def _s2_outcome(
        self, body: DialogueIn, actor: AuthContext, trace: TraceRecord
    ) -> DialogueOut:
        trace.stage = "s2"
        trace.route = "fallback"
        trace.escalated_to_s2 = True
        trace.s2_called = True
        started = time.perf_counter()
        try:
            reply = await self._s2.respond(body.text, actor)
        except Exception:
            reply = None
        trace.s2_elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
        if reply:
            # 非流式 provider：完整文本返回即首句可播；流式接入后改为首句时间。
            trace.s2_first_text_ms = trace.s2_elapsed_ms
            trace.route = "agent"
            trace.ux_code = None
            return DialogueOut(reply_text=reply, route="agent", needs_clarification=False)
        trace.ux_code = "UX-04"
        return DialogueOut(reply_text=UX_04, route="fallback", needs_clarification=False)

    async def _s1_sensitive(
        self, body: DialogueIn, actor: AuthContext, trace: TraceRecord
    ) -> DialogueOut:
        trace.stage = "safety"
        trace.route = "handoff"
        trace.rule_id = "safety.s1_sensitive"
        trace.tool_calls = ["care.work_order.create"]
        request = WorkOrderRequest(
            kind="sensitive_event", source_event_id=body.turn_id, detail=body.text
        )
        try:
            await self._work_orders.create(request, actor)
        except ToolError:
            trace.ux_code = "UX-08"
            return DialogueOut(reply_text=UX_08, route="handoff", needs_clarification=False)
        trace.work_order_created = True
        trace.ux_code = "UX-09"
        return DialogueOut(reply_text=SYMPTOM_REPLY, route="handoff", needs_clarification=False)
