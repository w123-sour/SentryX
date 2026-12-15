"""Day09 阶段三：工单恢复的接收、限次补试、对账、撤权与并发。"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest

from companion.care.work_order_recovery import (
    FailureNotice,
    InMemoryRecoveryRepository,
    RecoveryRejected,
    RecoveryTask,
    RecoveryUnavailable,
    WorkOrderRecoveryService,
)
from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError

START = datetime(2026, 12, 15, 2, 0, tzinfo=UTC)
NOTICE = FailureNotice(
    turn_id="sess_recovery-1",
    kind="help_request",
    code="DEPENDENCY_UNAVAILABLE",
    mcp_call_id="mcp_call_1",
    retries=1,
)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


def _actor(**changes: object) -> AuthContext:
    actor = AuthContext(
        actor_id="pad_recovery",
        role="device",
        device_id="pad_recovery",
        room_id="room_recovery",
        elder_id="elder_recovery",
        binding_version=3,
        identity_mode="verified",
    )
    return actor.model_copy(update=changes)


_UNSET = object()


def _service(
    repo: InMemoryRecoveryRepository | None = None,
    *,
    actor: object = _UNSET,
    lookup: object = None,
    create: object = _UNSET,
    notify: object = None,
    clock: Clock | None = None,
    max_attempts: int = 3,
) -> tuple[WorkOrderRecoveryService, InMemoryRecoveryRepository, Clock, list[tuple[str, str]]]:
    repository = repo or InMemoryRecoveryRepository()
    tick = clock or Clock()
    feedback: list[tuple[str, str]] = []
    resolved = _actor() if actor is _UNSET else actor

    async def resolve(task: RecoveryTask) -> AuthContext | None:
        return cast("AuthContext | None", resolved)

    async def default_lookup(source: str, current: AuthContext) -> str | None:
        return None

    async def default_create(source: str, kind: str, current: AuthContext) -> str | None:
        return "wo_recovered"

    async def default_notify(task: RecoveryTask, order_id: str) -> bool:
        feedback.append((task.task_id, order_id))
        return True

    service = WorkOrderRecoveryService(
        repository,
        resolve_actor=resolve,
        lookup_order=lookup or default_lookup,  # type: ignore[arg-type]
        create_order=(
            default_create if create is _UNSET else create  # type: ignore[arg-type]
        ),
        notify_result=notify or default_notify,  # type: ignore[arg-type]
        clock=tick,
        max_attempts=max_attempts,
    )
    return service, repository, tick, feedback


async def test_accept_queues_once_per_source() -> None:
    service, repo, _, _ = _service()
    first = await service.accept(NOTICE, _actor())
    second = await service.accept(NOTICE, _actor())

    assert first.state == "pending" and first.attempts == 0
    assert second.task_id == first.task_id and second.deduplicated
    assert len(repo.tasks) == 1
    task = repo.tasks[first.task_id]
    # 待办只保留关联与最小授权字段，不保存原文、令牌或完整上下文。
    assert set(task.__dataclass_fields__) == {
        "voice_session",
        "task_id",
        "source_event_id",
        "kind",
        "elder_id",
        "device_id",
        "binding_version",
        "state",
        "attempts",
        "created_at",
        "updated_at",
        "next_attempt_at",
        "expires_at",
        "lease_until",
        "order_id",
        "last_code",
        "stop_reason",
    }


@pytest.mark.parametrize(
    ("notice", "actor"),
    [
        (replace(NOTICE, code="FORBIDDEN"), _actor()),
        (replace(NOTICE, code="STATE_CONFLICT"), _actor()),
        (replace(NOTICE, kind="missed_dose"), _actor()),
        (replace(NOTICE, turn_id="sos-forged"), _actor()),
        (NOTICE, _actor(identity_mode="generic", elder_id=None)),
        (NOTICE, _actor(role="staff")),
    ],
)
async def test_accept_rejects_untrusted_or_terminal(
    notice: FailureNotice, actor: AuthContext
) -> None:
    service, repo, _, _ = _service()
    with pytest.raises(RecoveryRejected):
        await service.accept(notice, actor)
    assert repo.tasks == {}


async def test_accept_reports_storage_unavailable() -> None:
    class BrokenRepository(InMemoryRecoveryRepository):
        async def add(self, task: RecoveryTask) -> bool:
            raise RuntimeError("db down")

    service, _, _, _ = _service(BrokenRepository())
    with pytest.raises(RecoveryUnavailable):
        await service.accept(NOTICE, _actor())


async def test_success_finishes_and_notifies_once() -> None:
    service, repo, _, feedback = _service()
    await service.accept(NOTICE, _actor())

    outcome = await service.run_due()

    assert outcome is not None
    assert (outcome.state, outcome.order_id, outcome.attempts) == ("done", "wo_recovered", 1)
    assert outcome.feedback_sent and feedback == [(outcome.task_id, "wo_recovered")]
    assert repo.tasks[outcome.task_id].state == "done"
    assert await service.run_due() is None


async def test_retryable_failure_backs_off_then_exhausts() -> None:
    async def failing(source: str, kind: str, actor: AuthContext) -> str | None:
        raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "工单服务暂时不可用。")

    service, repo, clock, feedback = _service(create=failing)
    accepted = await service.accept(NOTICE, _actor())

    first = await service.run_due()
    assert first is not None and first.state == "pending" and first.code == "DEPENDENCY_UNAVAILABLE"
    clock.advance(6)
    second = await service.run_due()
    assert second is not None and second.state == "pending"
    clock.advance(16)
    third = await service.run_due()

    assert third is not None and third.state == "stopped"
    assert third.code == "RETRY_EXHAUSTED" and third.attempts == 3
    assert feedback == []
    assert repo.tasks[accepted.task_id].attempts == 3


async def test_dependency_failure_recovers_on_next_attempt() -> None:
    calls: list[str] = []

    async def flaky(source: str, kind: str, actor: AuthContext) -> str | None:
        calls.append(source)
        if len(calls) == 1:
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "工单服务暂时不可用。")
        return "wo_recovered"

    service, repo, clock, feedback = _service(create=flaky)
    accepted = await service.accept(NOTICE, _actor())

    first = await service.run_due()
    assert first is not None and (first.state, first.code) == ("pending", "DEPENDENCY_UNAVAILABLE")
    assert feedback == []

    clock.advance(6)
    second = await service.run_due()

    assert second is not None and (second.state, second.order_id) == ("done", "wo_recovered")
    assert second.attempts == 2
    assert calls == ["sess_recovery-1", "sess_recovery-1"]
    assert feedback == [(accepted.task_id, "wo_recovered")]
    assert len(repo.tasks) == 1


async def test_timeout_retry_reuses_same_source() -> None:
    sources: list[str] = []

    async def flaky(source: str, kind: str, actor: AuthContext) -> str | None:
        sources.append(source)
        if len(sources) == 1:
            raise TimeoutError
        return "wo_timeout"

    service, repo, clock, feedback = _service(create=flaky)
    await service.accept(NOTICE, _actor())

    first = await service.run_due()
    assert first is not None and (first.state, first.code) == ("pending", "DEPENDENCY_UNAVAILABLE")
    clock.advance(6)
    second = await service.run_due()

    assert second is not None and (second.state, second.order_id) == ("done", "wo_timeout")
    assert sources == ["sess_recovery-1", "sess_recovery-1"]
    assert len(repo.tasks) == 1
    assert feedback == [(second.task_id, "wo_timeout")]


async def test_existing_order_short_circuits_creation() -> None:
    async def lookup(source: str, actor: AuthContext) -> str | None:
        return "wo_existing"

    async def forbidden_create(source: str, kind: str, actor: AuthContext) -> str | None:
        raise AssertionError("must not create when an order already exists")

    service, _, _, feedback = _service(lookup=lookup, create=forbidden_create)
    await service.accept(NOTICE, _actor())
    outcome = await service.run_due()

    assert outcome is not None and (outcome.state, outcome.order_id) == ("done", "wo_existing")
    assert feedback == [(outcome.task_id, "wo_existing")]


async def test_revoked_identity_stops_without_write() -> None:
    calls: list[str] = []

    async def lookup(source: str, actor: AuthContext) -> str | None:
        calls.append("lookup")
        return None

    service, _, _, _ = _service(actor=None, lookup=lookup)
    await service.accept(NOTICE, _actor())
    outcome = await service.run_due()

    assert outcome is not None and (outcome.state, outcome.code) == ("stopped", "FORBIDDEN")
    assert calls == []


@pytest.mark.parametrize(
    "actor",
    [_actor(elder_id="other"), _actor(device_id="other"), _actor(binding_version=4)],
)
async def test_duplicate_notice_cannot_disclose_another_order(actor: AuthContext) -> None:
    service, repo, _, feedback = _service()
    accepted = await service.accept(NOTICE, _actor())
    done = await service.run_due()
    assert done is not None and done.order_id == "wo_recovered"
    with pytest.raises(RecoveryRejected, match=r"^FORBIDDEN$"):
        await service.accept(NOTICE, actor)
    assert len(repo.tasks) == 1
    assert feedback == [(accepted.task_id, done.order_id)]
    original = await service.accept(NOTICE, _actor())
    assert original.deduplicated and original.order_id == done.order_id


@pytest.mark.parametrize("version", [2, 4, None])
async def test_binding_change_stops_before_lookup(version: int | None) -> None:
    async def unexpected_lookup(source: str, actor: AuthContext) -> str | None:
        raise AssertionError("stale binding must not access the order")

    service, _, _, feedback = _service(
        actor=_actor(binding_version=version), lookup=unexpected_lookup
    )
    await service.accept(NOTICE, _actor())
    outcome = await service.run_due()

    assert outcome is not None and outcome.code == "FORBIDDEN"
    assert not feedback


async def test_without_proof_stops_instead_of_writing() -> None:
    service, repo, _, _ = _service(create=None)
    accepted = await service.accept(NOTICE, _actor())
    first = await service.run_due()

    assert first is not None and (first.state, first.code) == ("stopped", "PROOF_UNAVAILABLE")
    assert repo.tasks[accepted.task_id].attempts == 1


async def test_expired_task_stops() -> None:
    service, _, clock, _ = _service()
    await service.accept(NOTICE, _actor())
    clock.advance(31 * 60)
    outcome = await service.run_due()

    assert outcome is not None and outcome.code == "EXPIRED"


async def test_feedback_failure_keeps_done() -> None:
    async def broken_notify(task: RecoveryTask, order_id: str) -> bool:
        raise RuntimeError("session gone")

    service, repo, _, _ = _service(notify=broken_notify)
    accepted = await service.accept(NOTICE, _actor())
    outcome = await service.run_due()

    assert outcome is not None and outcome.state == "done" and not outcome.feedback_sent
    assert repo.tasks[accepted.task_id].order_id == "wo_recovered"


async def test_concurrent_accept_and_claim_are_single() -> None:
    service, repo, _, _ = _service()
    outcomes = await asyncio.gather(*(service.accept(NOTICE, _actor()) for _ in range(5)))
    assert len(repo.tasks) == 1
    assert len({outcome.task_id for outcome in outcomes}) == 1

    ran = await asyncio.gather(service.run_due(), service.run_due())
    finished = [item for item in ran if item is not None]
    assert len(finished) == 1 and finished[0].state == "done"


async def test_lease_expiry_reclaims_interrupted_task() -> None:
    service, repo, clock, _ = _service()
    accepted = await service.accept(NOTICE, _actor())
    clock.advance(1)
    claimed = await repo.claim_due(clock.now, "crashed-worker", clock.now + timedelta(seconds=30))
    assert claimed is not None and claimed.attempts == 1

    clock.advance(31)
    recovered = await service.run_due()

    assert recovered is not None and recovered.state == "done"
    assert recovered.attempts == 2
    assert repo.tasks[accepted.task_id].order_id == "wo_recovered"


@pytest.mark.parametrize("late_failure", [True, False])
async def test_reclaimed_lease_ignores_late_worker(late_failure: bool) -> None:
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_create(source: str, kind: str, actor: AuthContext) -> str:
        started.set()
        await release.wait()
        if late_failure:
            raise TimeoutError
        return "wo_existing"

    async def lookup(source: str, actor: AuthContext) -> str | None:
        return "wo_existing" if started.is_set() else None

    service, repo, clock, feedback = _service(lookup=lookup, create=slow_create, max_attempts=1)
    accepted = await service.accept(NOTICE, _actor())
    first = asyncio.create_task(service.run_due())
    await asyncio.wait_for(started.wait(), timeout=2)
    clock.advance(31)
    recovered = await service.run_due()
    release.set()
    assert await first is None
    assert recovered is not None and recovered.state == "done" and recovered.attempts == 1
    assert repo.tasks[accepted.task_id].state == "done"
    assert feedback == [(accepted.task_id, "wo_existing")]


@pytest.mark.parametrize("existing", [None, "wo_committed"])
async def test_expired_final_lease_only_reconciles(existing: str | None) -> None:
    async def lookup(source: str, actor: AuthContext) -> str | None:
        return existing

    async def unexpected_create(source: str, kind: str, actor: AuthContext) -> str | None:
        raise AssertionError("no fourth write attempt")

    service, repo, clock, feedback = _service(lookup=lookup, create=unexpected_create)
    accepted = await service.accept(NOTICE, _actor())
    for attempt in range(1, 4):
        claim = await repo.claim_due(clock.now, "crashed", clock.now + timedelta(seconds=30))
        assert claim is not None and claim.attempts == attempt
        clock.advance(31)
    outcome = await service.run_due()
    assert outcome is not None and outcome.attempts == 3
    assert repo.tasks[accepted.task_id].attempts == 3
    if existing:
        assert (outcome.state, outcome.order_id) == ("done", existing)
        assert feedback == [(accepted.task_id, existing)]
    else:
        assert (outcome.state, outcome.code) == ("stopped", "RETRY_EXHAUSTED")
        assert feedback == []
    assert await service.run_due() is None
