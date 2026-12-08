"""Day01 对话样例：冻结路由、身份与故障回退断言。

样例是数据而不是测试常量，Day02 的 DialogueGateway 直接消费同一份文件。
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from companion.contracts.models import Contract, Id
from companion.dialogue.api import DialogueIn, Route

S1Status = Literal["ok", "timeout", "unavailable"]
S2Status = Literal["ok", "fail"]
AuthorizationStatus = Literal["allowed", "foreign_thread", "unauthenticated"]
HttpStatus = Literal[200, 401, 403, 409, 422]
UxCode = Literal["UX-02", "UX-03", "UX-04", "UX-08", "UX-09"]
TraceStage = Literal["safety", "rule", "s1", "clarify", "s2", "internal"]

ROUTES: frozenset[str] = frozenset({"direct", "clarify", "agent", "handoff", "fallback"})
DEFAULT_SAMPLES_PATH = (
    Path(__file__).resolve().parents[3] / "contracts" / "fixtures" / "dialogue.samples.v1.json"
)


class TurnAlignment(Contract):
    """最终转写与轮次的冻结约束，对应方案 A 修订说明第 6 节。"""

    accepted_event: Literal["asr.final.v1"] = "asr.final.v1"
    ignored_event: Literal["asr.partial.v1"] = "asr.partial.v1"
    one_final_per_turn: Literal[True] = True
    partial_triggers_write: Literal[False] = False
    superseded_trace_field: Literal["superseded"] = "superseded"


class SampleIdentity(Contract):
    mode: Literal["verified", "generic"]
    elder_id: Id | None = None
    role: Literal["device", "staff"] = "device"

    @model_validator(mode="after")
    def check_elder_binding(self) -> SampleIdentity:
        if (self.mode == "generic") != (self.elder_id is None):
            raise ValueError("generic 身份必须 elder_id=null，verified 身份必须提供 elder_id")
        return self


class SamplePreconditions(Contract):
    s1: S1Status = "ok"
    s2: S2Status = "ok"
    authorization: AuthorizationStatus = "allowed"
    replay: bool = False


class TraceExpectation(Contract):
    stage: TraceStage
    rule_id: str | None = None
    s1_status: S1Status = "ok"
    escalated_to_s2: bool = False
    superseded: int = Field(default=0, ge=0)


class SampleExpected(Contract):
    http_status: HttpStatus = 200
    route: Route | None = None
    needs_clarification: bool = False
    reply_contains: list[str] = Field(default_factory=list)
    ux_code: UxCode | None = None
    s2_called: bool = False
    tool_calls: list[str] = Field(default_factory=list)
    work_order_created: bool = False
    personal_data_used: bool = False
    trace: TraceExpectation

    @model_validator(mode="after")
    def check_response_contract(self) -> SampleExpected:
        if self.http_status == 200:
            if self.route is None:
                raise ValueError("成功样例必须给出 route")
            if not self.reply_contains:
                raise ValueError("成功样例必须给出至少一个回复关键词")
            if self.needs_clarification != (self.route == "clarify"):
                raise ValueError("needs_clarification 必须与 clarify 路由一致")
            if self.route in {"direct", "clarify", "handoff"} and self.s2_called:
                raise ValueError("direct/clarify/handoff 不得调用 S2")
            if self.route == "fallback" and self.ux_code != "UX-04":
                raise ValueError("fallback 必须使用 UX-04")
            return self
        if self.route is not None:
            raise ValueError("错误样例不得给出 route")
        if self.needs_clarification or self.s2_called or self.tool_calls:
            raise ValueError("错误样例不得包含任何业务副作用")
        return self


class DialogueSample(Contract):
    sample_id: Id
    description: str = Field(min_length=1, max_length=200)
    identity: SampleIdentity
    input: DialogueIn
    preconditions: SamplePreconditions
    expected: SampleExpected

    @model_validator(mode="after")
    def check_identity_boundary(self) -> DialogueSample:
        if self.identity.mode == "generic" and self.expected.personal_data_used:
            raise ValueError("generic 身份不得使用个人数据")
        if self.preconditions.authorization == "allowed":
            if self.expected.http_status != 200:
                raise ValueError("授权通过的样例应为 200")
        elif self.expected.http_status == 200:
            raise ValueError("授权失败或未认证的样例不得返回 200")
        return self


class DialogueSampleSet(Contract):
    version: Literal[1]
    frozen_at: date
    turn_alignment: TurnAlignment
    samples: list[DialogueSample] = Field(min_length=1)

    @model_validator(mode="after")
    def check_coverage(self) -> DialogueSampleSet:
        sample_ids = [sample.sample_id for sample in self.samples]
        if len(sample_ids) != len(set(sample_ids)):
            raise ValueError("sample_id 必须全局唯一")
        routes = {sample.expected.route for sample in self.samples if sample.expected.route}
        if routes != ROUTES:
            missing = ROUTES - routes
            raise ValueError(f"样例未覆盖全部路由，缺少：{sorted(missing)}")
        modes = {sample.identity.mode for sample in self.samples}
        if modes != {"verified", "generic"}:
            raise ValueError("样例必须同时覆盖 verified 与 generic")
        return self


def load_dialogue_samples(path: Path | None = None) -> DialogueSampleSet:
    """加载并校验 Day01 对话样例集。"""

    source = path or DEFAULT_SAMPLES_PATH
    payload = json.loads(source.read_text(encoding="utf-8"))
    return DialogueSampleSet.model_validate(payload)
