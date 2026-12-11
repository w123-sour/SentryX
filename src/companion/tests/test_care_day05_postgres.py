"""Care restart, outbox, and approvals against a migrated PostgreSQL test database."""

import asyncio
import os
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from companion.care.api import (
    Change,
    ChangeIn,
    ChangeReview,
    Confirmation,
    ConfirmIn,
    Plan,
    PlanChanges,
)
from companion.care.call_delivery import consume_call_delivery
from companion.care.reminders import ReminderInstance
from companion.care.scheduler import run_once
from companion.care.sql_port import PostgresCareWrites
from companion.care.sql_reminders import PostgresReminderRepository
from companion.contracts.events import CallDelivery, CallDeliveryPayload, CallRequested
from companion.contracts.ports import AuthContext
from companion.domain import models
from companion.platform.http import ContractError

START = datetime(2026, 12, 7, 0, 0, tzinfo=UTC)
CareDatabase = tuple[async_sessionmaker[AsyncSession], str, str]


@pytest.fixture
async def care_db() -> AsyncIterator[CareDatabase]:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL must point to a migrated PostgreSQL test database")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    elder_id, plan_id = uuid4().hex, uuid4().hex
    try:
        async with sessions.begin() as session:
            session.add(models.Elder(elder_id=elder_id))
            await session.flush()
            session.add(
                models.MedicationPlan(
                    plan_id=plan_id,
                    elder_id=elder_id,
                    medication_label="Test medication",
                    drug_name="Test medication",
                    dose="1",
                    schedule={"times": ["08:00"]},
                    schedule_times=["08:00"],
                    start_date=date(2026, 12, 7),
                    starts_on=date(2026, 12, 7),
                )
            )
        yield sessions, elder_id, plan_id
    finally:
        try:
            async with sessions.begin() as session:
                reminders = select(models.ReminderInstance.reminder_id).where(
                    models.ReminderInstance.plan_id == plan_id,
                )
                attempts = select(models.ReminderCallAttempt.call_id).where(
                    models.ReminderCallAttempt.reminder_id.in_(reminders),
                )
                await session.execute(
                    delete(models.CareCallOutbox).where(
                        models.CareCallOutbox.call_id.in_(attempts),
                    )
                )
                await session.execute(
                    delete(models.ReminderCallAttempt).where(
                        models.ReminderCallAttempt.reminder_id.in_(reminders),
                    )
                )
                await session.execute(
                    delete(models.CareIdempotencyReceipt).where(
                        models.CareIdempotencyReceipt.actor_id == elder_id,
                    )
                )
                await session.execute(
                    delete(models.ReminderInstance).where(
                        models.ReminderInstance.plan_id == plan_id,
                    )
                )
                await session.execute(
                    delete(models.WorkOrder).where(
                        models.WorkOrder.elder_id == elder_id,
                    )
                )
                await session.execute(
                    delete(models.MedicationPlanChange).where(
                        models.MedicationPlanChange.plan_id == plan_id,
                    )
                )
                await session.execute(
                    delete(models.MedicationPlan).where(
                        models.MedicationPlan.plan_id == plan_id,
                    )
                )
                await session.execute(delete(models.Elder).where(models.Elder.elder_id == elder_id))
        finally:
            await engine.dispose()


async def building(elder_id: str) -> str:
    return "test_building"


async def thread_allowed(thread_id: str, actor: AuthContext) -> bool:
    return thread_id == "authorized_thread"


async def elder_allowed(actor: AuthContext, elder_id: str) -> bool:
    return actor.actor_id == elder_id


async def device(elder_id: str) -> str:
    return "test_device"


class RecordingPublisher:
    def __init__(self) -> None:
        self.calls: list[CallRequested] = []
        self.fail = True

    async def publish(self, event: CallRequested) -> None:
        self.calls.append(event)
        if self.fail:
            raise TimeoutError("lost publisher acknowledgment")


async def test_replay_restart_and_late_confirmation(care_db: CareDatabase) -> None:
    sessions, elder_id, plan_id = care_db
    now = START
    publisher = RecordingPublisher()
    writes = PostgresCareWrites(
        sessions,
        clock=lambda: now,
        resolve_building=building,
        authorize_thread=thread_allowed,
        authorize_elder=elder_allowed,
    )

    class TestPlanRepository(PostgresReminderRepository):
        async def list_plans_for_date(self, business_date: date) -> Sequence[Plan]:
            return [
                plan
                for plan in await super().list_plans_for_date(business_date)
                if plan.plan_id == plan_id
            ]

        async def list_waiting_reminders(self) -> Sequence[ReminderInstance]:
            return [
                reminder
                for reminder in await super().list_waiting_reminders()
                if reminder.plan_id == plan_id
            ]

    async def tick() -> None:
        # Each tick simulates reconstruction of the repository after restart.
        repo = TestPlanRepository(sessions)
        await run_once(
            clock=lambda: now,
            repository=repo,
            resolve_device=device,
            resolve_building=building,
            call_validity=timedelta(minutes=5),
            outbox=repo,
            publisher=publisher,
            trace_id="test_trace",
        )

    with pytest.raises(TimeoutError):
        await tick()
    first = publisher.calls[0]
    receipt = CallDelivery(
        event_id=uuid4().hex,
        occurred_at=now,
        trace_id="test_trace",
        payload=CallDeliveryPayload(
            call_id=first.payload.call_id,
            status="offline",
            reason="device_offline",
        ),
    )
    repo = PostgresReminderRepository(sessions)
    assert await consume_call_delivery(receipt, repository=repo) == "updated"
    assert await consume_call_delivery(receipt, repository=repo) == "ignored"

    publisher.fail = False
    await tick()
    await tick()
    assert publisher.calls == [first, first]
    actor = AuthContext(
        actor_id=elder_id,
        role="device",
        identity_mode="verified",
        elder_id=elder_id,
        device_id="test_device",
    )

    async def confirm(result: Confirmation, key: str) -> ReminderInstance:
        value = await writes.execute(
            "confirm_reminder",
            actor,
            {
                "elder_id": elder_id,
                "plan_id": plan_id,
                "idempotency_key": key,
                "body": ConfirmIn(
                    reminder_id=first.payload.reference_id,
                    result=result,
                    thread_id="authorized_thread",
                ),
            },
        )
        assert isinstance(value, ReminderInstance)
        return value

    assert (await confirm("not_taken", "pending")).state == "waiting"
    now += timedelta(minutes=5)
    await tick()
    assert publisher.calls[-1].payload.call_id != first.payload.call_id
    assert publisher.calls[-1].payload.reference_id == first.payload.reference_id
    now += timedelta(minutes=10)
    await asyncio.gather(tick(), tick())
    assert len(publisher.calls) == 3
    late = await confirm("confirmed", "late")
    assert (late.state, late.last_outcome) == ("escalated", "confirmed")
    assert await confirm("confirmed", "late") == late
    async with sessions() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(models.WorkOrder)
            .where(
                models.WorkOrder.source_event_id == first.payload.reference_id,
                models.WorkOrder.status == "open",
            )
        )
        assert count == 1


async def test_approval_version_and_key_are_scoped_to_request(care_db: CareDatabase) -> None:
    sessions, elder_id, plan_id = care_db
    writes = PostgresCareWrites(
        sessions,
        clock=lambda: START,
        resolve_building=building,
        authorize_thread=thread_allowed,
        authorize_elder=elder_allowed,
    )
    staff = AuthContext(actor_id=elder_id, role="staff", identity_mode="generic")
    doctor = AuthContext(actor_id=elder_id, role="doctor", identity_mode="generic")

    async def submit(version: int, key: str) -> Change:
        body = ChangeIn(
            elder_id=elder_id,
            plan_id=plan_id,
            base_plan_version=version,
            changes=PlanChanges(schedule_times=["09:00"], ends_on=None),
            reason="test change",
        )
        result = await writes.execute(
            "request_plan_change",
            staff,
            {
                "body": body,
                "idempotency_key": key,
            },
        )
        assert isinstance(result, Change)
        return result

    async def review(change: Change, note: str = "approved", actor: AuthContext = doctor) -> object:
        return await writes.execute(
            "review_plan_change",
            actor,
            {
                "change_id": change.change_id,
                "idempotency_key": "same-review-key",
                "body": ChangeReview(decision="approve", note=note),
            },
        )

    first, duplicate = await asyncio.gather(submit(1, "first"), submit(1, "first"))
    assert first == duplicate
    stale = await submit(1, "stale")
    approved = await review(first)
    assert await review(first) == approved
    with pytest.raises(ContractError, match="不一致"):
        await review(first, note="changed request")
    with pytest.raises(ContractError, match="无权"):
        await review(first, actor=doctor.model_copy(update={"actor_id": "unbound"}))
    with pytest.raises(ContractError, match="版本"):
        await review(stale)
    second = await submit(2, "second")
    await review(second)
    async with sessions() as session:
        plan = await session.get(models.MedicationPlan, plan_id)
        assert plan is not None and plan.version == 3 and plan.schedule_times == ["09:00"]
        saved_stale = await session.get(models.MedicationPlanChange, stale.change_id)
        assert saved_stale is not None and saved_stale.status == "pending"
