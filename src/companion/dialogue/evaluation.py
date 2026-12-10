"""Day05 frozen 200-sample dialogue evaluation set (140/20/40)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import model_validator

from companion.contracts.models import Contract, Id, Text
from companion.dialogue.api import Route

Split = Literal["direct", "complex_or_clarify", "sensitive"]
IntentName = Literal["chat", "medication", "opera", "movie", "weather", "health", "other"]

DEFAULT_EVAL_PATH = Path(__file__).resolve().parents[3] / "eval" / "dialogue_eval.v1.json"
TOTAL_SAMPLES = 200
EXPECTED_DISTRIBUTION: dict[str, int] = {
    "direct": 140,
    "complex_or_clarify": 20,
    "sensitive": 40,
}


class EvalSample(Contract):
    """One frozen case with stable ID, expected route and personal-data expectation.

    ``expected_tool`` is only set when the runtime Trace records that call in
    ``tool_calls`` (weather/media/work order). ``medication.self`` is a rule, so
    it uses ``expected_rule`` instead. ``personal_data_used`` mirrors the runtime
    Trace flag so replay can validate permission behavior automatically.
    """

    case_id: Id
    split: Split
    text: Text
    expected_intent: IntentName
    expected_route: Route
    personal_data_used: bool
    expected_tool: str | None = None
    expected_rule: str | None = None


class DialogueEvalSet(Contract):
    version: Literal[1] = 1
    frozen_at: date
    distribution: dict[Split, int]
    sensitive_intent_in_metrics: Literal[False] = False
    samples: list[EvalSample]

    @model_validator(mode="after")
    def check_frozen_contract(self) -> DialogueEvalSet:
        if len(self.samples) != TOTAL_SAMPLES:
            raise ValueError(f"评测集必须正好 {TOTAL_SAMPLES} 条")
        counts = dict.fromkeys(EXPECTED_DISTRIBUTION, 0)
        seen: set[str] = set()
        for sample in self.samples:
            if sample.case_id in seen:
                raise ValueError(f"case_id 重复：{sample.case_id}")
            seen.add(sample.case_id)
            counts[sample.split] += 1
            if sample.split == "sensitive":
                if sample.expected_route != "handoff" or sample.personal_data_used:
                    raise ValueError(f"{sample.case_id} 敏感样例必须 handoff 且不得使用个人数据")
            elif sample.split == "direct" and sample.expected_route != "direct":
                raise ValueError(f"{sample.case_id} 直达样例的期望路由必须是 direct")
            elif sample.split == "complex_or_clarify" and sample.expected_route not in {
                "agent",
                "clarify",
            }:
                raise ValueError(f"{sample.case_id} 复杂/澄清样例只能期望 agent 或 clarify")
        if counts != EXPECTED_DISTRIBUTION:
            raise ValueError(f"样本分布不符合 140/20/40：{counts}")
        if dict(self.distribution) != EXPECTED_DISTRIBUTION:
            raise ValueError("distribution 字段与冻结口径不一致")
        return self


def load_dialogue_eval(path: Path | None = None) -> DialogueEvalSet:
    source = path or DEFAULT_EVAL_PATH
    return DialogueEvalSet.model_validate_json(source.read_text(encoding="utf-8"))
