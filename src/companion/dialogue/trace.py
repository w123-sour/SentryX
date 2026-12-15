"""Decision trace for dialogue routing and Day02 evidence."""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import Field

from companion.contracts.models import Contract, Id, IdentityMode, Role, Score
from companion.dialogue.api import Route

TraceStage = Literal["safety", "rule", "s1", "clarify", "s2", "internal"]
S1Status = Literal["ok", "timeout", "unavailable"]


class TraceRecord(Contract):
    trace_id: Id
    request_id: Id
    thread_id: Id
    turn_id: Id
    elder_id: Id | None = None
    route: Route | None = None
    stage: TraceStage = "internal"
    rule_id: str | None = None
    s1_status: S1Status = "ok"
    s1_intent: str | None = None
    s1_confidence: Score | None = None
    s1_elapsed_ms: float = 0.0
    s1_needs_escalation: bool = False
    s1_needs_clarification: bool = False
    clarify_reason: str | None = None
    escalated_to_s2: bool = False
    s2_called: bool = False
    s2_elapsed_ms: float = 0.0
    # 本轮带给 S2 的多轮上下文条数；通用身份固定为 0（不带个人历史出网）
    history_turns: int = 0
    # S2 首句可播文本耗时；流式 provider 在首个增量到达时置位，
    # 非流式 provider 退化为完整文本返回时间。
    s2_first_text_ms: float | None = None
    tool_calls: list[str] = Field(default_factory=list)
    work_order_created: bool = False
    # C09：把 MCP/Care 回执里的工单号写入 trace，便于按调用对账数据库结果。
    work_order_id: Id | None = None
    ux_code: str | None = None
    personal_data_used: bool = False
    replay: bool = False
    latency_ms: float = 0.0
    model_version: str = "mock-v0"
    # D6③：运行模式（身份模式）与调用角色，随每条 trace 落档便于按模式/角色下钻。
    # 带默认值以兼容未显式传这两个字段的构造点。
    identity_mode: IdentityMode = "generic"
    role: Role = "device"


class TraceSink(Protocol):
    def record(self, trace: TraceRecord) -> None: ...


class InMemoryTraceSink:
    def __init__(self) -> None:
        self.records: list[TraceRecord] = []

    def record(self, trace: TraceRecord) -> None:
        self.records.append(trace)
