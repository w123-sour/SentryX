"""Care 侧工单恢复：失败移交的幂等接收、限次补试与结果对账。

本模块不依赖 MCP SDK；协议事件由接入层转换为 FailureNotice。
待办持久化仓储由成员 1 的迁移落地，测试用内存仓储，SQL 只做既有工单的对账查询。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol, cast
from uuid import uuid4

from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError

RecoveryState = Literal["pending", "processing", "reconciling", "done", "stopped"]
DEFAULT_MAX_ATTEMPTS = 3
RecoveryKind = Literal["help_request", "sensitive_event"]
RETRYABLE_CODES = frozenset({"DEPENDENCY_UNAVAILABLE"})
VOICE_KINDS = frozenset({"help_request", "sensitive_event"})

ResolveActor = Callable[["RecoveryTask"], Awaitable[AuthContext | None]]
LookupOrder = Callable[[str, AuthContext], Awaitable[str | None]]
CreateOrder = Callable[[str, RecoveryKind, AuthContext], Awaitable[str | None]]
NotifyResult = Callable[["RecoveryTask", str], Awaitable[bool]]


@dataclass(frozen=True)
class FailureNotice:
    """移交事件的可信投影：只有关联与审计字段，不含身份或原文。"""

    turn_id: str
    kind: str
    code: str
    mcp_call_id: str
    retries: int = 0


@dataclass(frozen=True)
class RecoveryTask:
    task_id: str
    source_event_id: str
    kind: RecoveryKind
    elder_id: str
    device_id: str
    binding_version: int
    state: RecoveryState
    attempts: int
    created_at: datetime
    updated_at: datetime
    next_attempt_at: datetime
    expires_at: datetime
    lease_until: datetime | None = None
    order_id: str | None = None
    last_code: str | None = None
    stop_reason: str | None = None
    voice_session: str | None = None

    def claim(self, now: datetime, lease_until: datetime, max_attempts: int) -> RecoveryTask:
        # Once all write attempts are spent, only look for a lost receipt.
        readonly = self.state == "reconciling" or self.attempts >= max_attempts
        return replace(
            self,
            state="reconciling" if readonly else "processing",
            attempts=self.attempts if readonly else self.attempts + 1,
            lease_until=lease_until,
            updated_at=now,
        )


@dataclass(frozen=True)
class RecoveryOutcome:
    task_id: str
    state: RecoveryState
    order_id: str | None
    code: str | None
    attempts: int
    deduplicated: bool = False
    feedback_sent: bool = False


class RecoveryRejected(Exception):
    """不可移交的错误或不可信输入，调用方应保持 UX-08。"""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class RecoveryUnavailable(Exception):
    """待办无法持久化；不得声称已排队。"""


class RecoveryRepository(Protocol):
    async def find_by_source(self, source_event_id: str) -> RecoveryTask | None: ...

    async def add(self, task: RecoveryTask) -> bool:
        """Return False when the same source already has a task."""
        ...

    async def claim_due(
        self,
        now: datetime,
        worker_id: str,
        lease_until: datetime,
        *,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> RecoveryTask | None:
        """Atomically reserve one attempt or a read-only reconciliation lease."""
        ...

    async def save(self, task: RecoveryTask, *, claimed: RecoveryTask) -> bool:
        """Update only if the claimed lease has not been replaced."""
        ...


class InMemoryRecoveryRepository:
    """测试与评测用：按来源唯一，领取时原子加租约。"""

    def __init__(self) -> None:
        self.tasks: dict[str, RecoveryTask] = {}
        self._by_source: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def find_by_source(self, source_event_id: str) -> RecoveryTask | None:
        async with self._lock:
            task_id = self._by_source.get(source_event_id)
            return self.tasks.get(task_id) if task_id else None

    async def add(self, task: RecoveryTask) -> bool:
        async with self._lock:
            if task.source_event_id in self._by_source:
                return False
            self.tasks[task.task_id] = task
            self._by_source[task.source_event_id] = task.task_id
            return True

    async def claim_due(
        self,
        now: datetime,
        worker_id: str,
        lease_until: datetime,
        *,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    ) -> RecoveryTask | None:
        async with self._lock:
            candidates = sorted(self.tasks.values(), key=lambda task: task.created_at)
            for task in candidates:
                reclaimable = task.state in ("processing", "reconciling") and (
                    task.lease_until is None or task.lease_until <= now
                )
                due = task.state == "pending" and task.next_attempt_at <= now
                if not (due or reclaimable):
                    continue
                claimed = task.claim(now, lease_until, max_attempts)
                self.tasks[task.task_id] = claimed
                return claimed
            return None

    async def save(self, task: RecoveryTask, *, claimed: RecoveryTask) -> bool:
        async with self._lock:
            if self.tasks.get(task.task_id) != claimed:
                return False
            self.tasks[task.task_id] = task
            return True


class WorkOrderRecoveryService:
    def __init__(
        self,
        repository: RecoveryRepository,
        *,
        resolve_actor: ResolveActor,
        lookup_order: LookupOrder,
        create_order: CreateOrder | None = None,
        notify_result: NotifyResult | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        ttl: timedelta = timedelta(minutes=30),
        lease: timedelta = timedelta(seconds=30),
        backoff: Sequence[timedelta] = (
            timedelta(seconds=5),
            timedelta(seconds=15),
            timedelta(seconds=45),
        ),
    ) -> None:
        self._repository = repository
        self._resolve_actor = resolve_actor
        self._lookup_order = lookup_order
        self._create_order = create_order
        self._notify_result = notify_result
        self._clock = clock
        self._max_attempts = max_attempts
        self._ttl = ttl
        self._lease = lease
        self._backoff = tuple(backoff)

    async def accept(
        self, notice: FailureNotice, actor: AuthContext, *, voice_session: str | None = None
    ) -> RecoveryOutcome:
        """Only retryable, verifiable voice failures enter the queue."""
        if notice.code not in RETRYABLE_CODES:
            raise RecoveryRejected(notice.code)
        if notice.kind not in VOICE_KINDS or not notice.turn_id.startswith("sess_"):
            raise RecoveryRejected("FORBIDDEN")
        if not notice.mcp_call_id or actor.role != "device" or actor.identity_mode != "verified":
            raise RecoveryRejected("FORBIDDEN")
        if actor.elder_id is None or actor.device_id is None or actor.binding_version is None:
            raise RecoveryRejected("FORBIDDEN")

        now = self._clock()
        task = RecoveryTask(
            task_id=f"rec_{uuid4().hex}",
            source_event_id=notice.turn_id,
            kind=cast(RecoveryKind, notice.kind),
            elder_id=actor.elder_id,
            device_id=actor.device_id,
            binding_version=actor.binding_version,
            state="pending",
            attempts=0,
            created_at=now,
            updated_at=now,
            next_attempt_at=now,
            expires_at=now + self._ttl,
            last_code=notice.code,
            voice_session=voice_session,
        )
        try:
            added = await self._repository.add(task)
        except Exception as error:  # 仓储不可用时保持 UX-08，不能伪报已排队
            raise RecoveryUnavailable("恢复待办暂时不可用。") from error
        if added:
            return _outcome(task)
        existing = await self._repository.find_by_source(notice.turn_id)
        if existing is None:
            raise RecoveryUnavailable("恢复待办暂时不可用。")
        if not _same_identity(existing, actor):
            raise RecoveryRejected("FORBIDDEN")
        return _outcome(existing, deduplicated=True)

    async def run_due(self) -> RecoveryOutcome | None:
        """Claim one due task and drive it to done or stopped."""
        now = self._clock()
        task = await self._repository.claim_due(
            now, "recovery", now + self._lease, max_attempts=self._max_attempts
        )
        if task is None:
            return None

        if now >= task.expires_at:
            return await self._stop(task, "EXPIRED")
        actor = await self._resolve_actor(task)
        if actor is None or not _same_identity(task, actor):
            return await self._stop(task, "FORBIDDEN")

        existing = await self._lookup_order(task.source_event_id, actor)
        if existing is not None:
            return await self._finish(task, existing)

        if task.state == "reconciling" or task.attempts > self._max_attempts:
            return await self._stop(task, "RETRY_EXHAUSTED")
        if self._create_order is None:
            return await self._stop(task, "PROOF_UNAVAILABLE")
        try:
            order_id = await self._create_order(task.source_event_id, task.kind, actor)
        except ContractError as error:
            return await self._fail(task, error.code)
        except TimeoutError:
            return await self._fail(task, "DEPENDENCY_UNAVAILABLE")
        if not order_id:
            return await self._stop(task, "INVALID_RECEIPT")
        return await self._finish(task, order_id)

    async def _fail(self, task: RecoveryTask, code: str) -> RecoveryOutcome | None:
        if code not in RETRYABLE_CODES:
            return await self._stop(task, code)
        if task.attempts >= self._max_attempts:
            return await self._stop(task, "RETRY_EXHAUSTED")
        delay = self._backoff[min(task.attempts - 1, len(self._backoff) - 1)]
        now = self._clock()
        pending = replace(
            task,
            state="pending",
            next_attempt_at=now + delay,
            lease_until=None,
            last_code=code,
            updated_at=now,
        )
        if not await self._repository.save(pending, claimed=task):
            return None
        return _outcome(pending)

    async def _finish(self, task: RecoveryTask, order_id: str) -> RecoveryOutcome | None:
        now = self._clock()
        done = replace(
            task,
            state="done",
            order_id=order_id,
            lease_until=None,
            last_code=None,
            updated_at=now,
        )
        if not await self._repository.save(done, claimed=task):
            return None
        sent = False
        if self._notify_result is not None:
            try:
                sent = await self._notify_result(done, order_id)
            except Exception:  # 反馈失败只影响反馈，不重新建单
                sent = False
        return _outcome(done, feedback_sent=sent)

    async def _stop(self, task: RecoveryTask, reason: str) -> RecoveryOutcome | None:
        now = self._clock()
        stopped = replace(
            task,
            state="stopped",
            lease_until=None,
            stop_reason=reason,
            last_code=reason,
            updated_at=now,
        )
        if not await self._repository.save(stopped, claimed=task):
            return None
        return _outcome(stopped)


def _same_identity(task: RecoveryTask, actor: AuthContext) -> bool:
    return (
        actor.role == "device"
        and actor.identity_mode == "verified"
        and actor.elder_id == task.elder_id
        and actor.device_id == task.device_id
        and actor.binding_version == task.binding_version
    )


def _outcome(task: RecoveryTask, **extra: bool) -> RecoveryOutcome:
    return RecoveryOutcome(
        task_id=task.task_id,
        state=task.state,
        order_id=task.order_id,
        code=task.stop_reason or task.last_code,
        attempts=task.attempts,
        **extra,
    )
