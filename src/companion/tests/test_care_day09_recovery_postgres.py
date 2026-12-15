"""Day09 阶段三：恢复服务在真实库上的对账、无证明停止与撤权。"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import Order, OrderIn
from companion.care.sql_work_order_recovery import SqlWorkOrderLookup
from companion.care.work_order_recovery import (
    FailureNotice,
    InMemoryRecoveryRepository,
    RecoveryOutcome,
    WorkOrderRecoveryService,
)
from companion.domain import models
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.db_store import SqlPlatformRepository
from companion.tests.test_care_day07_phase3_postgres import (
    DATABASE,
    START,
    FakeClock,
    care_port,
    committed_sessions,
    contexts,
    seed_platform,
)
from companion.tests.test_voice_turn_id_frozen import _channel, _runtime
from companion.voice.turns import TurnRegistry

TEXT = "快来帮我，我的银行卡密码是 123456，房间的灯坏了"
postgres = pytest.mark.skipif(not DATABASE, reason="Requires migrated TEST_DATABASE_URL")


@postgres
async def test_recovery_reconciles_committed_order() -> None:
    prefix = uuid4().hex
    async with committed_sessions() as (sessions, seed_prefix):
        seed = await seed_platform(sessions, seed_prefix)
        platform = SqlPlatformRepository(sessions)
        runtime = _runtime([])
        runtime._turns = TurnRegistry(clock=lambda: 0.0)
        channel = _channel("sess_" + prefix)
        channel.device_id = seed.device
        runtime._channels[seed.device] = channel
        writes = care_port(
            sessions, platform, PlatformAuthorizer(platform), FakeClock(START), runtime
        )
        device = contexts(seed)["device"]
        await runtime._emit_transcript(
            channel, {"type": "call_text", "kind": "asr_final", "text": TEXT}
        )
        turn = channel.turn_id
        assert turn

        created = await writes.execute(
            "create_work_order",
            device,
            {"body": OrderIn(source_event_id=turn, kind="help_request", detail=TEXT)},
        )
        assert isinstance(created, Order)
        # 模拟“已提交但回执丢失”：恢复只能找回该单，禁止再次写入。
        lookup = SqlWorkOrderLookup(sessions, platform.active_elder_scope)

        async def forbidden_create(source: str, kind: str, actor: object) -> str | None:
            raise AssertionError("existing order must short-circuit creation")

        notified: list[str] = []

        async def notify(task: object, order_id: str) -> bool:
            notified.append(order_id)
            return True

        async def resolve(task: object) -> object:
            return device

        repo = InMemoryRecoveryRepository()
        service = WorkOrderRecoveryService(
            repo,
            resolve_actor=resolve,  # type: ignore[arg-type]
            lookup_order=lookup.find,
            create_order=forbidden_create,
            notify_result=notify,
            clock=lambda: START,
        )
        accepted = await service.accept(
            FailureNotice(turn, "help_request", "DEPENDENCY_UNAVAILABLE", "mcp_r01"), device
        )
        outcome = await service.run_due()

        assert accepted.state == "pending"
        assert outcome is not None and isinstance(outcome, RecoveryOutcome)
        assert (outcome.state, outcome.order_id) == ("done", created.order_id)
        assert notified == [created.order_id]
        assert await _count(sessions, turn) == 1
        assert (await lookup.find(turn, device)) == created.order_id
        # 跨身份查询不可见，也不泄露单号。
        stranger = device.model_copy(update={"elder_id": seed.elder + "_other"})
        assert await lookup.find(turn, stranger) is None

        runtime._channels.clear()
        await runtime.aclose()


@postgres
async def test_recovery_without_proof_or_binding_never_writes() -> None:
    prefix = uuid4().hex
    async with committed_sessions() as (sessions, seed_prefix):
        seed = await seed_platform(sessions, seed_prefix)
        platform = SqlPlatformRepository(sessions)
        runtime = _runtime([])
        runtime._turns = TurnRegistry(clock=lambda: 0.0)
        channel = _channel("sess_" + prefix)
        channel.device_id = seed.device
        runtime._channels[seed.device] = channel
        care_port(sessions, platform, PlatformAuthorizer(platform), FakeClock(START), runtime)
        device = contexts(seed)["device"]
        await runtime._emit_transcript(
            channel, {"type": "call_text", "kind": "asr_final", "text": TEXT}
        )
        turn = channel.turn_id
        assert turn
        lookup = SqlWorkOrderLookup(sessions, platform.active_elder_scope)
        repo = InMemoryRecoveryRepository()

        async def resolve_none(task: object) -> object:
            return None

        no_proof = WorkOrderRecoveryService(
            repo,
            resolve_actor=resolve_none,  # type: ignore[arg-type]
            lookup_order=lookup.find,
            clock=lambda: START,
        )
        await no_proof.accept(
            FailureNotice(turn, "help_request", "DEPENDENCY_UNAVAILABLE", "mcp_r02"), device
        )
        stopped = await no_proof.run_due()
        assert stopped is not None and stopped.code == "FORBIDDEN"

        async def resolve(task: object) -> object:
            return device

        service = WorkOrderRecoveryService(
            repo,
            resolve_actor=resolve,  # type: ignore[arg-type]
            lookup_order=lookup.find,
            create_order=None,
            clock=lambda: START,
        )
        await runtime._emit_transcript(
            channel, {"type": "call_text", "kind": "asr_final", "text": TEXT}
        )
        turn2 = channel.turn_id
        assert turn2 and turn2 != turn
        await service.accept(
            FailureNotice(turn2, "help_request", "DEPENDENCY_UNAVAILABLE", "mcp_r03"), device
        )
        outcome = await service.run_due()
        assert outcome is not None and outcome.code == "PROOF_UNAVAILABLE"
        assert await _count(sessions, turn2) == 0

        runtime._channels.clear()
        await runtime.aclose()


async def _count(sessions: async_sessionmaker[AsyncSession], source: str) -> int:
    async with sessions() as session:
        total = await session.scalar(
            select(func.count())
            .select_from(models.WorkOrder)
            .where(models.WorkOrder.source_event_id == source)
        )
    return int(total or 0)
