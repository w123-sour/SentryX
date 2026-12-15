"""E24: independent PostgreSQL transactions, restarts and lost acknowledgements."""

import asyncio
import hashlib
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import OrderIn
from companion.care.recovery_queue import RecoveryQueue
from companion.care.work_order_recovery import FailureNotice, RecoveryRejected
from companion.contracts.ports import AuthContext
from companion.domain import models
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.db_store import SqlPlatformRepository
from companion.platform.http import ContractError, fingerprint_for_hash, session_fingerprint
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
from companion.voice.runtime import SpeechRuntime

pytestmark = pytest.mark.skipif(not DATABASE, reason="Requires migrated TEST_DATABASE_URL")
TEXT = "快来帮我，教学标记不能入库"
OP = "get_work_order_recovery"


@asynccontextmanager
async def fixture() -> AsyncIterator[
    tuple[
        RecoveryQueue,
        AuthContext,
        FailureNotice,
        SpeechRuntime,
        async_sessionmaker[AsyncSession],
        str,
    ]
]:
    async with committed_sessions() as (sessions, prefix):
        seed = await seed_platform(sessions, prefix)
        actor = contexts(seed)["device"]
        token, _ = await SqlPlatformRepository(sessions).create_session(actor)
        marker = session_fingerprint.set(
            fingerprint_for_hash(hashlib.sha256(token.encode()).hexdigest())
        )
        speech = _runtime([])
        channel = _channel("sess_" + uuid4().hex)
        channel.device_id = seed.device
        speech._channels[seed.device] = channel
        try:
            await speech._emit_transcript(
                channel, {"type": "call_text", "kind": "asr_final", "text": TEXT}
            )
            assert channel.turn_id
            notice = FailureNotice(
                channel.turn_id, "help_request", "DEPENDENCY_UNAVAILABLE", "mcp_test", 1
            )
            yield RecoveryQueue(sessions, speech), actor, notice, speech, sessions, token
        finally:
            session_fingerprint.reset(marker)
            speech._channels.clear()
            await speech.aclose()


async def test_parallel_delivery_claim_and_exact_session() -> None:
    async with fixture() as (queue, actor, notice, speech, sessions, token):
        with pytest.raises(RecoveryRejected):
            await queue.handoff_verified(notice, actor, "改写内容")
        assert await queue.find_by_source(notice.turn_id) is None
        await asyncio.gather(*(queue.handoff_verified(notice, actor, TEXT) for _ in range(3)))
        outcomes = await asyncio.gather(
            queue.service.run_due(), RecoveryQueue(sessions, speech).service.run_due()
        )
        assert [o.state for o in outcomes if o] == ["done"]
        args: dict[str, object] = {"turn_id": notice.turn_id}
        assert (await queue.execute(OP, actor, args)).state == "done"
        async with sessions() as db:
            row = (
                await db.scalars(
                    select(models.CareIdempotencyReceipt).where(
                        models.CareIdempotencyReceipt.idempotency_key == notice.turn_id
                    )
                )
            ).one()
            payload = json.dumps(row.response, ensure_ascii=False)
            assert TEXT not in payload and token not in payload
            order = (
                await db.scalars(
                    select(models.WorkOrder).where(
                        models.WorkOrder.source_event_id == notice.turn_id
                    )
                )
            ).one()
            assert order.order_id == row.response["order_id"] and TEXT not in (order.detail or "")
        other = session_fingerprint.set("another-session")
        try:
            with pytest.raises(ContractError) as denied:
                await queue.execute(OP, actor, args)
            assert denied.value.status_code == 404
        finally:
            session_fingerprint.reset(other)


@pytest.mark.parametrize("reason", ["logout", "rebind", "cancel"])
async def test_revocation_after_enqueue(reason: str) -> None:
    async with fixture() as (queue, actor, notice, speech, sessions, token):
        await queue.handoff_verified(notice, actor, TEXT)
        if reason == "logout":
            await SqlPlatformRepository(sessions).delete_session(token)
        elif reason == "cancel":
            assert actor.device_id
            channel = speech._channels[actor.device_id]
            speech._turns.cancel(actor.device_id, channel.session_id, notice.turn_id)
        else:
            async with sessions.begin() as db:
                binding = await db.get(models.DeviceBinding, actor.device_id)
                assert binding
                binding.binding_version += 1
        result = await queue.service.run_due()
        assert result and result.state == "stopped" and result.order_id is None
        assert await queue.lookup(notice.turn_id, actor) is None


async def test_database_lease_fences_late_worker() -> None:
    async with fixture() as (queue, actor, notice, _, _, _):
        await queue.handoff_verified(notice, actor, TEXT)
        now = datetime.now(UTC)
        first = await queue.claim_due(now, "one", now + timedelta(seconds=1))
        assert first
        later = now + timedelta(seconds=2)
        second = await queue.claim_due(later, "two", later + timedelta(seconds=30), max_attempts=1)
        assert second and second.state == "reconciling" and second.attempts == 1
        assert not await queue.save(first, claimed=first)
        assert await queue.find_by_source(notice.turn_id) == second


@pytest.mark.parametrize("committed", [True, False])
async def test_fresh_process_reconciles_only_committed_order(committed: bool) -> None:
    async with fixture() as (queue, actor, notice, speech, sessions, _):
        platform = SqlPlatformRepository(sessions)
        if committed:
            port = care_port(
                sessions, platform, PlatformAuthorizer(platform), FakeClock(START), speech
            )
            await port.execute(
                "create_work_order",
                actor,
                {"body": OrderIn(kind="help_request", source_event_id=notice.turn_id, detail=TEXT)},
            )
        await queue.handoff_verified(notice, actor, TEXT)
        # A fresh interpreter has neither the originating speech registry nor the request context.
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            """
import asyncio,os
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from companion.care.recovery_queue import RecoveryQueue
async def check():
    engine=create_async_engine(os.environ['TEST_DATABASE_URL'])
    try:
        service=RecoveryQueue(async_sessionmaker(engine),None).service
        outcome=await service.run_due()
        assert outcome is not None
    finally:
        await engine.dispose()
asyncio.run(check())
""",
        )
        assert await asyncio.wait_for(process.wait(), 30) == 0
        saved = await queue.find_by_source(notice.turn_id)
        assert saved
        if committed:
            assert saved.state == "done" and saved.order_id
            assert await queue.lookup(notice.turn_id, actor) == saved.order_id
        else:
            assert saved.state == "stopped" and saved.stop_reason == "PROOF_UNAVAILABLE"
            assert not await queue.lookup(notice.turn_id, actor)
