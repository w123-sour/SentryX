"""S1 adapter boundary: failures are typed so routing can fall back safely."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from companion.system_one.base import Decision, Intent

S1Status = Literal["ok", "timeout", "unavailable"]


class SystemOneFailure(Exception):
    """Base class for S1 failures that must not be treated as a decision."""


class SystemOneTimeout(SystemOneFailure):
    """The local classifier exceeded its budget."""


class SystemOneUnavailable(SystemOneFailure):
    """The local classifier is not loaded or cannot run."""


@dataclass(frozen=True)
class S1Decision:
    """Internal S1 result: never fabricates intent/confidence on failure."""

    status: S1Status
    intent: Intent | None = None
    confidence: float | None = None
    is_sensitive: bool = False
    needs_escalation: bool = True
    needs_clarification: bool = False
    privacy_constrained: bool = False
    model_version: str = "mock-v0"
    elapsed_ms: float = 0.0

    def __post_init__(self) -> None:
        if self.elapsed_ms < 0:
            raise ValueError("elapsed_ms 必须非负")
        if not self.model_version:
            raise ValueError("model_version 不能为空")
        if self.status == "ok":
            if self.intent is None or self.confidence is None:
                raise ValueError("ok 状态必须提供 intent 与 confidence")
            if not 0.0 <= self.confidence <= 1.0:
                raise ValueError("confidence 必须在 0..1")
            return
        if self.intent is not None or self.confidence is not None:
            raise ValueError("非 ok 状态不得携带 intent/confidence")
        if self.needs_clarification:
            raise ValueError("非 ok 状态不得要求澄清")
        if not self.needs_escalation:
            raise ValueError("非 ok 状态必须升级 S2")

    @classmethod
    def from_decision(
        cls,
        decision: Decision,
        *,
        elapsed_ms: float,
        needs_clarification: bool = False,
        privacy_constrained: bool | None = None,
    ) -> S1Decision:
        return cls(
            status="ok",
            intent=decision.intent,
            confidence=decision.confidence,
            is_sensitive=decision.is_sensitive,
            needs_escalation=decision.needs_escalation,
            needs_clarification=needs_clarification,
            privacy_constrained=(
                decision.privacy_constrained if privacy_constrained is None else privacy_constrained
            ),
            model_version=decision.model_version,
            elapsed_ms=elapsed_ms,
        )

    @classmethod
    def timeout(cls, *, elapsed_ms: float, model_version: str) -> S1Decision:
        return cls(
            status="timeout",
            needs_escalation=True,
            model_version=model_version,
            elapsed_ms=elapsed_ms,
        )

    @classmethod
    def unavailable(cls, *, elapsed_ms: float, model_version: str) -> S1Decision:
        return cls(
            status="unavailable",
            needs_escalation=True,
            model_version=model_version,
            elapsed_ms=elapsed_ms,
        )

    def to_trace_fields(self) -> dict[str, object]:
        return {
            "s1_status": self.status,
            "s1_intent": self.intent.value if self.intent is not None else None,
            "s1_confidence": self.confidence,
            "s1_needs_escalation": self.needs_escalation,
            "s1_needs_clarification": self.needs_clarification,
            "model_version": self.model_version,
            "s1_elapsed_ms": self.elapsed_ms,
        }
