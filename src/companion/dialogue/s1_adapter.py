"""Async System One adapter: 200ms budget, typed failures, no fabricated results."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Protocol

from companion.contracts.ports import AuthContext
from companion.dialogue.s1 import (
    S1Decision,
    SystemOneTimeout,
    SystemOneUnavailable,
)
from companion.security.auth import IdentityType
from companion.security.guards import RuntimeContext
from companion.system_one.base import Decision, SystemOneClassifier

logger = logging.getLogger(__name__)


class ClarificationPolicy(Protocol):
    """Decide whether an S1 result needs clarification before routing."""

    def __call__(self, text: str, decision: Decision) -> bool: ...


class NoClarificationPolicy:
    """Default Day03 policy: rules own common clarification; S1 does not guess."""

    def __call__(self, text: str, decision: Decision) -> bool:
        return False


class SystemOneAdapter:
    """Wrap a synchronous classifier with a bounded async boundary."""

    def __init__(
        self,
        classifier: SystemOneClassifier,
        *,
        timeout_ms: int = 200,
        default_model_version: str = "mock-v0",
        clarification_policy: ClarificationPolicy | None = None,
    ) -> None:
        if timeout_ms <= 0:
            raise ValueError("timeout_ms 必须大于 0")
        self._classifier = classifier
        self._timeout_seconds = timeout_ms / 1000
        self._default_model_version = default_model_version
        self._clarification_policy = clarification_policy or NoClarificationPolicy()

    async def classify(self, text: str, auth: AuthContext) -> S1Decision:
        started = time.perf_counter()
        ctx = self._to_runtime_context(auth)
        try:
            decision = await asyncio.wait_for(
                asyncio.to_thread(self._classifier.classify, text, ctx),
                timeout=self._timeout_seconds,
            )
        except (SystemOneTimeout, TimeoutError):
            return S1Decision.timeout(
                elapsed_ms=self._elapsed_ms(started),
                model_version=self._default_model_version,
            )
        except SystemOneUnavailable:
            return S1Decision.unavailable(
                elapsed_ms=self._elapsed_ms(started),
                model_version=self._default_model_version,
            )
        except Exception as error:
            logger.warning("S1 classifier unavailable: %s", type(error).__name__)
            return S1Decision.unavailable(
                elapsed_ms=self._elapsed_ms(started),
                model_version=self._default_model_version,
            )

        elapsed_ms = self._elapsed_ms(started)
        needs_clarification = (
            False if decision.is_sensitive else self._clarification_policy(text, decision)
        )
        return S1Decision.from_decision(
            decision,
            elapsed_ms=elapsed_ms,
            needs_clarification=needs_clarification,
            privacy_constrained=(decision.privacy_constrained or auth.identity_mode == "generic"),
        )

    def _to_runtime_context(self, auth: AuthContext) -> RuntimeContext:
        elder_id = auth.elder_id or ""
        return RuntimeContext(
            identity_type=self._identity_type(auth),
            subject=auth.actor_id,
            elder_id=elder_id,
            allowed_elder_ids=[elder_id] if elder_id else [],
            source="auth_context",
            privacy_constrained=auth.identity_mode == "generic",
        )

    @staticmethod
    def _identity_type(auth: AuthContext) -> IdentityType:
        if auth.role == "device":
            return IdentityType.DEVICE
        if auth.role == "family":
            return IdentityType.FAMILY
        return IdentityType.STAFF

    @staticmethod
    def _elapsed_ms(started: float) -> float:
        return round((time.perf_counter() - started) * 1000, 3)
