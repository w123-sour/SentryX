"""Care restart, outbox, and approvals against a migrated PostgreSQL test database."""

import asyncio
import os
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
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
from companion.care.reminder_job import ReminderJob
from companion.care.reminders import ReminderInstance, ensure_due_reminders
from companion.care.scheduler import run_once
from companion.care.sql_port import PostgresCareWrites
from companion.care.sql_reminders import PostgresReminderRepository
from companion.config import get_settings
from companion.contracts.events import CallDelivery, CallDeliveryPayload, CallRequested
from companion.contracts.ports import AuthContext, DeviceLoginIn, LoginIn, LoginOut
from companion.domain import models
from companion.main import create_app
from companion.platform.http import ContractError

START = datetime(2026, 12, 7, 0, 0, tzinfo=UTC)
CareDatabase = tuple[async_sessionmaker[AsyncSession], str, str]


@asynccontextmanager
async def care_database() -> AsyncIterator[CareDatabase]:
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


@pytest.fixture
async def care_db() -> AsyncIterator[CareDatabase]:
    async with care_database() as database:
        yield database


async def building(elder_id: str) -> str:
    return "test_building"


async def thread_allowed(thread_id: str, actor: AuthContext) -> bool:
    return thread_id == "authorized_thread"


async def elder_allowed(actor: AuthContext, elder_id: str) -> bool:
    return actor.actor_id == elder_id


async def device(elder_id: str) -> str:
    return "test_device"


class ScopedReminderRepository(PostgresReminderRepository):
    """Keep scheduler tests from acting on other plans in the test database."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], plan_id: str) -> None:
        super().__init__(sessions)
        self.plan_id = plan_id

    async def list_plans_for_date(self, business_date: date) -> Sequence[Plan]:
        return [
            plan
            for plan in await super().list_plans_for_date(business_date)
            if plan.plan_id == self.plan_id
        ]

    async def list_waiting_reminders(self) -> Sequence[ReminderInstance]:
        return [
            reminder
            for reminder in await super().list_waiting_reminders()
            if reminder.plan_id == self.plan_id
        ]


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

    async def tick() -> None:
        # Each tick simulates reconstruction of the repository after restart.
        repo = ScopedReminderRepository(sessions, plan_id)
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


class ConfirmationAuthorizer:
    """Supply a verified device session while leaving resource checks to Care."""

    def __init__(self, actor: AuthContext) -> None:
        self.actor = actor

    async def authenticate(self, token: str) -> AuthContext | None:
        return self.actor if token == "verified-device" else None

    async def authorize(
        self,
        actor: AuthContext,
        operation: str,
        arguments: dict[str, object],
    ) -> bool:
        return operation == "confirm_reminder" and actor.role == "device"

    async def login(self, payload: LoginIn) -> LoginOut | None:
        return None

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        return None


async def test_confirm_reminder_through_http_and_postgres(care_db: CareDatabase) -> None:
    sessions, elder_id, plan_id = care_db
    async with care_database() as (_, other_elder, other_plan):
        repo = PostgresReminderRepository(sessions)
        plans = {
            plan.plan_id: plan
            for plan in await repo.list_plans_for_date(START.date())
            if plan.plan_id in (plan_id, other_plan)
        }
        (own,) = await ensure_due_reminders(
            plans[plan_id],
            START.date(),
            now=START,
            repository=repo,
        )
        (other,) = await ensure_due_reminders(
            plans[other_plan],
            START.date(),
            now=START,
            repository=repo,
        )
        actor = AuthContext(
            actor_id=elder_id,
            role="device",
            identity_mode="verified",
            elder_id=elder_id,
            device_id="http-test-device",
        )
        owners = {"own-thread": elder_id, "other-thread": other_elder}

        async def authorize_thread(thread_id: str, context: AuthContext) -> bool:
            return owners.get(thread_id) == context.elder_id

        writes = PostgresCareWrites(
            sessions,
            clock=lambda: START + timedelta(minutes=1),
            resolve_building=building,
            authorize_thread=authorize_thread,
            authorize_elder=elder_allowed,
        )
        app = create_app(
            authorizer=ConfirmationAuthorizer(actor),
            domain_ports={"care": writes},
        )

        def confirm_path(reminder: ReminderInstance) -> str:
            return f"/api/v1/elders/{reminder.elder_id}/medications/{reminder.plan_id}/confirm"

        headers = {"Authorization": "Bearer verified-device", "Idempotency-Key": "http-confirm"}
        body = {"reminder_id": own.reminder_id, "thread_id": "own-thread", "result": "confirmed"}
        async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
            confirmed = await client.post(confirm_path(own), json=body, headers=headers)
            assert confirmed.status_code == 200, confirmed.text
            confirmed_data = confirmed.json()["data"]
            assert confirmed_data["state"] == "confirmed"
            assert confirmed_data["last_outcome"] == "confirmed"

            replay = await client.post(confirm_path(own), json=body, headers=headers)
            assert replay.status_code == 200
            assert replay.json()["data"] == confirmed_data

            changed = await client.post(
                confirm_path(own),
                json={**body, "result": "not_taken"},
                headers=headers,
            )
            assert changed.status_code == 409
            assert changed.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

            forbidden_requests = [
                (confirm_path(other), {**body, "reminder_id": other.reminder_id}),
                (confirm_path(own), {**body, "reminder_id": other.reminder_id}),
                (confirm_path(own), {**body, "thread_id": "other-thread"}),
            ]
            for path, forbidden_body in forbidden_requests:
                denied = await client.post(path, json=forbidden_body, headers=headers)
                assert denied.status_code == 403
                assert denied.json()["error"]["code"] == "FORBIDDEN"

            # Authorization must be evaluated again even when the exact receipt already exists.
            del owners["own-thread"]
            revoked = await client.post(confirm_path(own), json=body, headers=headers)
            assert revoked.status_code == 403

        async with sessions() as session:
            stored = await session.get(models.ReminderInstance, own.reminder_id)
            assert stored is not None
            assert (stored.state, stored.last_outcome) == ("confirmed", "confirmed")
            untouched = await session.get(models.ReminderInstance, other.reminder_id)
            assert untouched is not None
            assert (untouched.state, untouched.last_outcome, untouched.updated_at) == (
                "waiting",
                None,
                other.updated_at,
            )
            receipt = (
                await session.scalars(
                    select(models.CareIdempotencyReceipt).where(
                        models.CareIdempotencyReceipt.operation == "confirm_reminder",
                        models.CareIdempotencyReceipt.target_id.in_(
                            (own.reminder_id, other.reminder_id)
                        ),
                    )
                )
            ).one()
            assert receipt.actor_id == elder_id
            assert receipt.target_id == own.reminder_id
            assert receipt.idempotency_key == "http-confirm"
            assert receipt.response["request"] == body


@pytest.mark.parametrize("outcome", ["confirmed", "deadline", "restart_after_deadline"])
async def test_reminder_job_through_application_lifespan(
    care_db: CareDatabase,
    outcome: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions, elder_id, plan_id = care_db
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    get_settings.cache_clear()
    now = START
    publisher = RecordingPublisher()
    publisher.fail = False
    pass_finished = asyncio.Event()

    class LifecycleRepository(ScopedReminderRepository):
        def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
            super().__init__(factory, plan_id)
            self.passes = 0

        async def list_waiting_reminders(self) -> Sequence[ReminderInstance]:
            self.passes += 1
            if self.passes == 2:
                # The first pass has returned, including its database commit.
                pass_finished.set()
            return await super().list_waiting_reminders()

    def job_factory(factory: async_sessionmaker[AsyncSession]) -> ReminderJob:
        repo = LifecycleRepository(factory)
        return ReminderJob(
            repository=repo,
            outbox=repo,
            publisher=publisher,
            resolve_device=device,
            resolve_building=building,
            clock=lambda: now,
            poll_interval=timedelta(milliseconds=10),
            call_validity=timedelta(minutes=5),
        )

    async def run_with_restart_at(minute: int) -> None:
        nonlocal now
        now = START + timedelta(minutes=minute)
        pass_finished.clear()
        app = create_app(care_reminder_job=job_factory)
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(pass_finished.wait(), timeout=5)
        assert not any(task.get_name() == "care-reminders" for task in asyncio.all_tasks())

    try:
        await run_with_restart_at(0)
        (initial,) = publisher.calls
        reminder_id = initial.payload.reference_id
        if outcome == "confirmed":
            writes = PostgresCareWrites(
                sessions,
                clock=lambda: START + timedelta(minutes=1),
                resolve_building=building,
                authorize_thread=thread_allowed,
                authorize_elder=elder_allowed,
            )
            await writes.execute(
                "confirm_reminder",
                AuthContext(
                    actor_id=elder_id,
                    role="device",
                    identity_mode="verified",
                    elder_id=elder_id,
                    device_id="test_device",
                ),
                {
                    "elder_id": elder_id,
                    "plan_id": plan_id,
                    "idempotency_key": "confirmed",
                    "body": ConfirmIn(
                        reminder_id=reminder_id,
                        result="confirmed",
                        thread_id="authorized_thread",
                    ),
                },
            )
            for minute in (5, 10, 15):
                await run_with_restart_at(minute)
            expected_minutes = [0]
        elif outcome == "deadline":
            for minute in (5, 10, 15):
                await run_with_restart_at(minute)
            expected_minutes = [0, 5, 10]
        else:
            await run_with_restart_at(16)
            expected_minutes = [0]

        assert [call.occurred_at for call in publisher.calls] == [
            START + timedelta(minutes=minute) for minute in expected_minutes
        ]
        assert {call.payload.reference_id for call in publisher.calls} == {reminder_id}
        assert len({call.payload.call_id for call in publisher.calls}) == len(expected_minutes)

        async with sessions() as session:
            reminder = await session.get(models.ReminderInstance, reminder_id)
            assert reminder is not None
            orders = (
                await session.scalars(
                    select(models.WorkOrder).where(models.WorkOrder.source_event_id == reminder_id),
                )
            ).all()
            if outcome == "confirmed":
                assert reminder.state == "confirmed"
                assert not orders
            else:
                assert reminder.state == "escalated"
                (order,) = orders
                minute = 15 if outcome == "deadline" else 16
                assert order.created_at == START + timedelta(minutes=minute)
    finally:
        get_settings.cache_clear()


async def test_job_survives_failed_pass_and_cancels_inflight_work(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    blocked = asyncio.Event()
    finished = asyncio.Event()
    attempts = 0

    async def fake_pass(**arguments: object) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("simulated database failure")
        try:
            blocked.set()
            await asyncio.Future()
        finally:
            finished.set()

    monkeypatch.setattr("companion.care.reminder_job.run_once", fake_pass)

    def job_factory(factory: async_sessionmaker[AsyncSession]) -> ReminderJob:
        repo = PostgresReminderRepository(factory)
        return ReminderJob(
            repository=repo,
            outbox=repo,
            publisher=RecordingPublisher(),
            resolve_device=device,
            resolve_building=building,
            clock=lambda: START,
            poll_interval=timedelta(milliseconds=1),
            call_validity=timedelta(minutes=5),
        )

    app = create_app(care_reminder_job=job_factory)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(blocked.wait(), timeout=5)
        assert "Care reminder pass failed" in caplog.text
        # A blocked pass spans several configured intervals without another launch.
        await asyncio.sleep(0.01)
        assert attempts == 2
        assert not finished.is_set()
    assert finished.is_set()
