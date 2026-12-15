"""G3 第三阶段：E07 离线/未服/重启、E08 拒服与看板、E09 迟到确认的真库闭环。"""

import asyncio
import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from companion import main
from companion.care.api import ConfirmIn, Plan, PlanIn, PlanPatch
from companion.care.daily_facts import SqlDailyFactsGateway
from companion.care.missed_dose import escalate_missed_dose
from companion.care.reminders import EscalationDue, ReminderInstance, ensure_due_reminders
from companion.care.scheduler import run_once
from companion.care.sql_plans import SqlPlans
from companion.care.sql_port import PostgresCareWrites
from companion.care.sql_reminders import PostgresReminderRepository
from companion.config import get_settings
from companion.contracts.ports import AuthContext, DomainPort
from companion.domain import models
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.db_store import SqlPlatformRepository
from companion.services.defaults import build_services_port
from companion.tests.test_care_day05_postgres import (
    START,
    RecordingPublisher,
    ScopedReminderRepository,
)
from companion.tests.test_care_reminder_timeline import FakeClock

DATABASE = os.getenv("TEST_DATABASE_URL") or ""
pytestmark = pytest.mark.skipif(
    not DATABASE, reason="TEST_DATABASE_URL must point to a migrated PostgreSQL test database"
)

DEADLINE = START + timedelta(minutes=15)


@dataclass(frozen=True)
class Seed:
    elder: str
    room: str
    building: str
    device: str
    other_building: str
    staff: str
    peer_staff: str
    outside_staff: str
    doctor: str
    family: str


def contexts(seed: Seed) -> dict[str, AuthContext]:
    return {
        "device": AuthContext(
            actor_id=seed.device,
            role="device",
            device_id=seed.device,
            room_id=seed.room,
            elder_id=seed.elder,
            identity_mode="verified",
            binding_version=1,
        ),
        "staff": AuthContext(actor_id=seed.staff, role="staff", identity_mode="generic"),
        "peer": AuthContext(actor_id=seed.peer_staff, role="staff", identity_mode="generic"),
        "outside": AuthContext(actor_id=seed.outside_staff, role="staff", identity_mode="generic"),
        "doctor": AuthContext(actor_id=seed.doctor, role="doctor", identity_mode="generic"),
        "family": AuthContext(
            actor_id=seed.family,
            role="family",
            elder_id=seed.elder,
            identity_mode="verified",
        ),
    }


async def seed_platform(sessions: async_sessionmaker[AsyncSession], prefix: str) -> Seed:
    seed = Seed(
        elder=f"{prefix}_elder",
        room=f"{prefix}_room",
        building=f"{prefix}_building",
        device=f"{prefix}_device",
        other_building=f"{prefix}_other",
        staff=f"{prefix}_staff",
        peer_staff=f"{prefix}_peer",
        outside_staff=f"{prefix}_outside",
        doctor=f"{prefix}_doctor",
        family=f"{prefix}_family",
    )
    async with sessions.begin() as session:
        session.add(models.Elder(elder_id=seed.elder, display_name="教学长者"))
        session.add(models.Room(room_id=seed.room, building_id=seed.building, bed_count=1))
        await session.flush()
        session.add(models.Device(device_id=seed.device, room_id=seed.room))
        await session.flush()
        session.add(
            models.DeviceBinding(
                device_id=seed.device, room_id=seed.room, bed_no=1, elder_id=seed.elder
            )
        )
        session.add_all(
            [
                models.AccessBinding(
                    binding_id=f"{prefix}_b1",
                    actor_id=seed.staff,
                    role="staff",
                    building_id=seed.building,
                ),
                models.AccessBinding(
                    binding_id=f"{prefix}_b2",
                    actor_id=seed.peer_staff,
                    role="staff",
                    building_id=seed.building,
                ),
                models.AccessBinding(
                    binding_id=f"{prefix}_b3",
                    actor_id=seed.outside_staff,
                    role="staff",
                    building_id=seed.other_building,
                ),
                models.AccessBinding(
                    binding_id=f"{prefix}_b4",
                    actor_id=seed.doctor,
                    role="doctor",
                    elder_id=seed.elder,
                ),
                models.AccessBinding(
                    binding_id=f"{prefix}_b5",
                    actor_id=seed.family,
                    role="family",
                    elder_id=seed.elder,
                ),
            ]
        )
    return seed


@asynccontextmanager
async def isolated_sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    """A single connection backed by a savepoint; everything rolls back at exit."""
    engine = create_async_engine(DATABASE)
    try:
        async with engine.connect() as connection:
            await connection.begin()
            sessions = async_sessionmaker(
                connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
            )
            yield sessions
            await connection.rollback()
    finally:
        await engine.dispose()


@asynccontextmanager
async def committed_sessions() -> AsyncIterator[tuple[async_sessionmaker[AsyncSession], str]]:
    """Separate connections for real concurrency, with explicit cleanup afterwards."""
    engine = create_async_engine(DATABASE)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    prefix = uuid4().hex
    try:
        yield sessions, prefix
    finally:
        seed = Seed(
            elder=f"{prefix}_elder",
            room=f"{prefix}_room",
            building=f"{prefix}_building",
            device=f"{prefix}_device",
            other_building=f"{prefix}_other",
            staff=f"{prefix}_staff",
            peer_staff=f"{prefix}_peer",
            outside_staff=f"{prefix}_outside",
            doctor=f"{prefix}_doctor",
            family=f"{prefix}_family",
        )
        try:
            async with sessions.begin() as session:
                reminders = select(models.ReminderInstance.reminder_id).where(
                    models.ReminderInstance.elder_id == seed.elder
                )
                attempts = select(models.ReminderCallAttempt.call_id).where(
                    models.ReminderCallAttempt.reminder_id.in_(reminders)
                )
                await session.execute(
                    delete(models.CareCallOutbox).where(models.CareCallOutbox.call_id.in_(attempts))
                )
                await session.execute(
                    delete(models.ReminderCallAttempt).where(
                        models.ReminderCallAttempt.reminder_id.in_(reminders)
                    )
                )
                await session.execute(
                    delete(models.CareIdempotencyReceipt).where(
                        or_(
                            models.CareIdempotencyReceipt.actor_id.in_(
                                (
                                    seed.device,
                                    seed.staff,
                                    seed.peer_staff,
                                    seed.outside_staff,
                                    seed.doctor,
                                )
                            ),
                            models.CareIdempotencyReceipt.target_id.in_(
                                select(models.WorkOrder.order_id).where(
                                    models.WorkOrder.elder_id == seed.elder
                                )
                            ),
                        )
                    )
                )
                await session.execute(
                    delete(models.HealthRecord).where(models.HealthRecord.elder_id == seed.elder)
                )
                await session.execute(
                    delete(models.ConversationThread).where(
                        models.ConversationThread.elder_id == seed.elder
                    )
                )
                await session.execute(
                    delete(models.ReminderInstance).where(
                        models.ReminderInstance.elder_id == seed.elder
                    )
                )
                await session.execute(
                    delete(models.WorkOrder).where(models.WorkOrder.elder_id == seed.elder)
                )
                await session.execute(
                    delete(models.MedicationPlan).where(
                        models.MedicationPlan.elder_id == seed.elder
                    )
                )
                await session.execute(
                    delete(models.PlatformSession).where(
                        models.PlatformSession.actor_id.in_(
                            (
                                seed.device,
                                seed.staff,
                                seed.peer_staff,
                                seed.outside_staff,
                                seed.doctor,
                                seed.family,
                            )
                        )
                    )
                )
                await session.execute(
                    delete(models.AccessBinding).where(
                        models.AccessBinding.actor_id.in_(
                            (
                                seed.staff,
                                seed.peer_staff,
                                seed.outside_staff,
                                seed.doctor,
                                seed.family,
                            )
                        )
                    )
                )
                await session.execute(
                    delete(models.DeviceBinding).where(
                        models.DeviceBinding.device_id == seed.device
                    )
                )
                await session.execute(
                    delete(models.Device).where(models.Device.device_id == seed.device)
                )
                await session.execute(delete(models.Room).where(models.Room.room_id == seed.room))
                await session.execute(
                    delete(models.Elder).where(models.Elder.elder_id == seed.elder)
                )
        finally:
            await engine.dispose()


async def make_plan(
    sessions: async_sessionmaker[AsyncSession],
    platform: SqlPlatformRepository,
    doctor: AuthContext,
    elder: str,
    label: str,
) -> Plan:
    return await SqlPlans(sessions, platform.active_elder_scope).create_plan(
        doctor,
        elder,
        PlanIn(
            medication_label=label,
            schedule_times=["08:00"],
            starts_on=START.date(),
        ),
    )


async def make_reminder(sessions: async_sessionmaker[AsyncSession], plan: Plan) -> ReminderInstance:
    (reminder,) = await ensure_due_reminders(
        plan, START.date(), now=START, repository=PostgresReminderRepository(sessions)
    )
    return reminder


async def tick(
    sessions: async_sessionmaker[AsyncSession],
    platform: SqlPlatformRepository,
    clock: FakeClock,
    plan_id: str,
    publisher: RecordingPublisher,
) -> None:
    repo = ScopedReminderRepository(sessions, plan_id)
    await run_once(
        clock=lambda: clock.now,
        repository=repo,
        resolve_device=platform.device_of_elder,
        resolve_building=platform.building_of_elder,
        call_validity=timedelta(minutes=5),
        outbox=repo,
        publisher=publisher,
        trace_id="phase3",
    )


def care_port(
    sessions: async_sessionmaker[AsyncSession],
    platform: SqlPlatformRepository,
    authorizer: PlatformAuthorizer,
    clock: FakeClock,
    verify_turn: Callable[[str, int | None, str, str], bool] | None = None,
) -> PostgresCareWrites:
    async def authorize_elder(actor: AuthContext, elder_id: str) -> bool:
        return await authorizer.authorize(actor, "get_elder", {"elder_id": elder_id})

    async def authorize_building(actor: AuthContext, building_id: str) -> bool:
        return await platform.has_building_access(actor.actor_id, building_id)

    return PostgresCareWrites(
        sessions,
        clock=lambda: clock.now,
        resolve_building=platform.building_of_elder,
        authorize_thread=platform.owns_active_thread,
        authorize_elder=authorize_elder,
        authorize_building=authorize_building,
        work_order_scope=platform.active_work_order_scope,
        elder_scope=platform.active_elder_scope,
        building_of_room=platform.building_of_room,
        verify_health_source=verify_turn,
        verify_turn=verify_turn,
    )


@asynccontextmanager
async def care_app(
    monkeypatch: pytest.MonkeyPatch,
    sessions: async_sessionmaker[AsyncSession],
    platform: SqlPlatformRepository,
    writes: PostgresCareWrites,
    *,
    with_services: bool = False,
) -> AsyncIterator[AsyncClient]:
    settings = get_settings().model_copy(
        update={"database_url": DATABASE, "platform_store": "db", "tts_adapter": "mock"}
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "create_session_factory", lambda engine: sessions)
    monkeypatch.setattr(main, "_speech", None)
    authorizer = PlatformAuthorizer(platform)
    ports: dict[str, DomainPort] = {"care": writes}
    if with_services:
        ports["services"] = build_services_port(
            settings,
            authorizer=authorizer,
            session_factory=sessions,
            care=SqlDailyFactsGateway(sessions),
        )
    app = main.create_app(authorizer=authorizer, domain_ports=ports)
    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="https://test",
            ) as client,
        ):
            yield client
    finally:
        get_settings.cache_clear()


async def token_for(platform: SqlPlatformRepository, actor: AuthContext) -> str:
    token, _ = await platform.create_session(actor)
    return token


def headers(token: str, key: str | None = None) -> dict[str, str]:
    result = {"Authorization": f"Bearer {token}"}
    if key is not None:
        result["Idempotency-Key"] = key
    return result


async def test_e07_retry_after_plan_change_keeps_frozen_snapshot() -> None:
    async with isolated_sessions() as sessions:
        prefix = uuid4().hex
        seed = await seed_platform(sessions, prefix)
        platform = SqlPlatformRepository(sessions)
        doctor = contexts(seed)["doctor"]
        plan = await make_plan(sessions, platform, doctor, seed.elder, "原药名")
        reminder = await make_reminder(sessions, plan)

        clock = FakeClock(START)
        publisher = RecordingPublisher()
        publisher.fail = False
        await tick(sessions, platform, clock, plan.plan_id, publisher)

        updated = await SqlPlans(sessions, platform.active_elder_scope).update_plan(
            doctor,
            seed.elder,
            plan.plan_id,
            PlanPatch(medication_label="改后药名", expected_version=1),
        )
        assert (updated.medication_label, updated.version) == ("改后药名", 2)

        for minute in (5, 10, 15, 16):
            clock.now = START + timedelta(minutes=minute)
            await tick(sessions, platform, clock, plan.plan_id, publisher)

        assert len(publisher.calls) == 3
        assert [call.occurred_at for call in publisher.calls] == [
            START,
            START + timedelta(minutes=5),
            START + timedelta(minutes=10),
        ]
        assert len({call.payload.call_id for call in publisher.calls}) == 3
        assert {call.payload.reference_id for call in publisher.calls} == {reminder.reminder_id}
        # 计划改版后，重试仍使用实例创建时冻结的快照。
        assert [call.payload.medication_label for call in publisher.calls] == ["原药名"] * 3
        assert [call.payload.schedule_times for call in publisher.calls] == [["08:00"]] * 3

        async with sessions() as session:
            stored = await session.get(models.ReminderInstance, reminder.reminder_id)
            assert stored is not None
            assert (stored.state, stored.plan_version) == ("escalated", 1)
            assert stored.plan_snapshot["medication_label"] == "原药名"
            orders = (
                await session.scalars(
                    select(models.WorkOrder).where(
                        models.WorkOrder.source_event_id == reminder.reminder_id
                    )
                )
            ).all()
            assert len(orders) == 1
            assert orders[0].type == "missed_dose"
            assert orders[0].created_at == DEADLINE


async def test_e08_refusal_and_timeout_race_creates_one_order() -> None:
    async with committed_sessions() as (sessions, prefix):
        seed = await seed_platform(sessions, prefix)
        platform = SqlPlatformRepository(sessions)
        actors = contexts(seed)
        plan = await make_plan(sessions, platform, actors["doctor"], seed.elder, "教学用药")
        reminder = await make_reminder(sessions, plan)
        clock = FakeClock(START)
        publisher = RecordingPublisher()
        publisher.fail = False
        await tick(sessions, platform, clock, plan.plan_id, publisher)
        (first_call,) = publisher.calls

        clock.now = DEADLINE
        authorizer = PlatformAuthorizer(platform)
        writes = care_port(sessions, platform, authorizer, clock)

        async def escalate() -> object:
            return await escalate_missed_dose(
                EscalationDue(reminder.reminder_id, DEADLINE),
                clock=lambda: clock.now,
                repository=PostgresReminderRepository(sessions),
                resolve_building=platform.building_of_elder,
            )

        async def refuse() -> object:
            return await writes.execute(
                "confirm_reminder",
                actors["device"],
                {
                    "elder_id": seed.elder,
                    "plan_id": plan.plan_id,
                    "idempotency_key": "refusal-race",
                    "body": ConfirmIn(
                        reminder_id=reminder.reminder_id,
                        result="refused",
                        thread_id="med-" + first_call.payload.call_id,
                    ),
                },
            )

        # 同一提醒：超时扫描与明确拒服同时到达，行锁保证只落一张工单。
        await asyncio.gather(escalate(), refuse())
        async with sessions() as session:
            orders = (
                await session.scalars(
                    select(models.WorkOrder).where(
                        models.WorkOrder.source_event_id == reminder.reminder_id
                    )
                )
            ).all()
            assert len(orders) == 1
            stored = await session.get(models.ReminderInstance, reminder.reminder_id)
            assert stored is not None
            assert (stored.state, stored.last_outcome) == ("escalated", "refused")


async def test_e08_claim_and_close_permissions_on_real_sessions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with committed_sessions() as (sessions, prefix):
        seed = await seed_platform(sessions, prefix)
        platform = SqlPlatformRepository(sessions)
        actors = contexts(seed)
        plan = await make_plan(sessions, platform, actors["doctor"], seed.elder, "教学用药")
        reminder = await make_reminder(sessions, plan)
        clock = FakeClock(START)
        publisher = RecordingPublisher()
        publisher.fail = False
        await tick(sessions, platform, clock, plan.plan_id, publisher)
        (first_call,) = publisher.calls

        clock.now = START + timedelta(minutes=1)
        authorizer = PlatformAuthorizer(platform)
        writes = care_port(sessions, platform, authorizer, clock)
        tokens = {name: await token_for(platform, actor) for name, actor in actors.items()}

        async with care_app(monkeypatch, sessions, platform, writes) as client:
            refused = await client.post(
                f"/api/v1/elders/{seed.elder}/medications/{plan.plan_id}/confirm",
                headers=headers(tokens["device"], "refusal"),
                json={
                    "reminder_id": reminder.reminder_id,
                    "result": "refused",
                    "thread_id": "med-" + first_call.payload.call_id,
                },
            )
            assert refused.status_code == 200, refused.text
            assert refused.json()["data"]["state"] == "escalated"

            listing = await client.get("/api/v1/work-orders", headers=headers(tokens["staff"]))
            assert listing.status_code == 200
            (order,) = listing.json()["data"]["items"]
            order_path = f"/api/v1/work-orders/{order['order_id']}"

            assert (
                await client.get(order_path, headers=headers(tokens["family"]))
            ).status_code == 403
            assert (
                await client.get(order_path, headers=headers(tokens["outside"]))
            ).status_code == 403
            assert (
                await client.get(order_path, headers=headers(tokens["doctor"]))
            ).status_code == 200

            async def claim(name: str) -> Response:
                return await client.post(
                    f"{order_path}/claim",
                    headers=headers(tokens[name], f"claim-{name}"),
                    json={"expected_version": 1},
                )

            first, second = await asyncio.gather(claim("staff"), claim("peer"))
            statuses = sorted([first.status_code, second.status_code])
            assert statuses == [200, 409]
            winner = "staff" if first.status_code == 200 else "peer"
            loser = "peer" if winner == "staff" else "staff"

            async def close(name: str, key: str, resolution: str = "已电话确认并补服") -> Response:
                return await client.post(
                    f"{order_path}/close",
                    headers=headers(tokens[name], key),
                    json={"expected_version": 2, "resolution": resolution},
                )

            assert (await close("doctor", "close-doctor")).status_code == 403
            assert (await close("family", "close-family")).status_code == 403
            assert (await close("outside", "close-outside")).status_code == 403
            assert (await close(loser, "close-loser")).status_code == 409

            closed = await close(winner, "close-winner")
            assert closed.status_code == 200, closed.text
            body = closed.json()["data"]
            assert body["status"] == "closed"
            assert body["assignee_id"] == actors[winner].actor_id
            assert body["resolution"] == "已电话确认并补服"
            assert body["closed_at"] is not None
            assert body["version"] == 3

            replay = await close(winner, "close-winner")
            assert replay.status_code == 200
            assert replay.json()["data"] == body
            conflict = await close(winner, "close-winner", "换了结论")
            assert conflict.status_code == 409
            assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

        async with sessions() as session:
            stored = await session.get(models.WorkOrder, order["order_id"])
            assert stored is not None
            assert (stored.status, stored.assignee_id, stored.version) == (
                "closed",
                actors[winner].actor_id,
                3,
            )
            assert stored.closed_at == clock.now
            receipt = await session.scalar(
                select(models.CareIdempotencyReceipt).where(
                    models.CareIdempotencyReceipt.operation == "close_work_order",
                    models.CareIdempotencyReceipt.target_id == order["order_id"],
                )
            )
            assert receipt is not None and receipt.actor_id == actors[winner].actor_id


async def test_e09_late_confirmation_keeps_claimed_order_and_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with isolated_sessions() as sessions:
        prefix = uuid4().hex
        seed = await seed_platform(sessions, prefix)
        platform = SqlPlatformRepository(sessions)
        actors = contexts(seed)
        plan = await make_plan(sessions, platform, actors["doctor"], seed.elder, "教学用药")
        reminder = await make_reminder(sessions, plan)

        clock = FakeClock(START)
        publisher = RecordingPublisher()
        publisher.fail = False
        for minute in (0, 5, 10, 15):
            clock.now = START + timedelta(minutes=minute)
            await tick(sessions, platform, clock, plan.plan_id, publisher)
        assert len(publisher.calls) == 3
        (_, _, third_call) = publisher.calls

        authorizer = PlatformAuthorizer(platform)
        writes = care_port(sessions, platform, authorizer, clock)
        tokens = {name: await token_for(platform, actor) for name, actor in actors.items()}
        afternoon = START + timedelta(minutes=16)
        late = START + timedelta(hours=16, minutes=30)  # 次日 00:30 Asia/Shanghai
        close_time = START + timedelta(hours=24, minutes=30)  # 次日 08:30 Asia/Shanghai

        async with care_app(monkeypatch, sessions, platform, writes, with_services=True) as client:
            async with sessions() as session:
                order = await session.scalar(
                    select(models.WorkOrder).where(
                        models.WorkOrder.source_event_id == reminder.reminder_id
                    )
                )
                assert order is not None
                order_id = order.order_id
                order_detail = order.detail
            clock.now = afternoon

            claimed = await client.post(
                f"/api/v1/work-orders/{order_id}/claim",
                headers=headers(tokens["staff"], "claim-e09"),
                json={"expected_version": 1},
            )
            assert claimed.status_code == 200, claimed.text
            assert claimed.json()["data"]["status"] == "in_progress"

            clock.now = late
            path = f"/api/v1/elders/{seed.elder}/medications/{plan.plan_id}/confirm"
            body = {
                "reminder_id": reminder.reminder_id,
                "result": "confirmed",
                "thread_id": "med-" + third_call.payload.call_id,
            }
            confirmed = await client.post(
                path, headers=headers(tokens["device"], "late"), json=body
            )
            assert confirmed.status_code == 200, confirmed.text
            data = confirmed.json()["data"]
            assert (data["state"], data["last_outcome"]) == ("escalated", "confirmed")

            replay = await client.post(path, headers=headers(tokens["device"], "late"), json=body)
            assert replay.json()["data"] == data

            async with sessions() as session:
                stored_order = await session.get(models.WorkOrder, order_id)
                assert stored_order is not None
                assert (
                    stored_order.status,
                    stored_order.assignee_id,
                    stored_order.version,
                    stored_order.detail,
                ) == ("in_progress", actors["staff"].actor_id, 2, order_detail)
                receipts = (
                    await session.scalars(
                        select(models.CareIdempotencyReceipt).where(
                            models.CareIdempotencyReceipt.operation == "confirm_reminder",
                            models.CareIdempotencyReceipt.target_id == reminder.reminder_id,
                        )
                    )
                ).all()
                assert len(receipts) == 1

            report_path = "/api/v1/family/reports/daily"
            first_day = await client.get(
                report_path,
                headers=headers(tokens["family"]),
                params={"elder_id": seed.elder, "business_date": "2026-12-07"},
            )
            assert first_day.status_code == 200, first_day.text
            first_summary = first_day.json()["data"]["summary"]
            assert "用药提醒已转人工跟进。" in first_summary
            assert "长者自述已服。" not in first_summary

            second_day = await client.get(
                report_path,
                headers=headers(tokens["family"]),
                params={"elder_id": seed.elder, "business_date": "2026-12-08"},
            )
            assert second_day.status_code == 200, second_day.text
            second_data = second_day.json()["data"]
            assert "长者自述已服。" in second_data["summary"]
            assert "护工已完成人工跟进。" not in second_data["summary"]
            repeat_report = await client.get(
                report_path,
                headers=headers(tokens["family"]),
                params={"elder_id": seed.elder, "business_date": "2026-12-08"},
            )
            assert repeat_report.json()["data"]["report_version"] == second_data["report_version"]

            clock.now = close_time
            closed = await client.post(
                f"/api/v1/work-orders/{order_id}/close",
                headers=headers(tokens["staff"], "close-e09"),
                json={"expected_version": 2, "resolution": "已上门核对，长者补服"},
            )
            assert closed.status_code == 200, closed.text
            assert closed.json()["data"]["closed_at"] is not None

            after_close = await client.get(
                report_path,
                headers=headers(tokens["family"]),
                params={"elder_id": seed.elder, "business_date": "2026-12-08"},
            )
            assert after_close.status_code == 200, after_close.text
            after_data = after_close.json()["data"]
            assert "长者自述已服。" in after_data["summary"]
            assert "护工已完成人工跟进。" in after_data["summary"]
            assert after_data["report_version"] == second_data["report_version"] + 1

            async with sessions() as session:
                stored_order = await session.get(models.WorkOrder, order_id)
                assert stored_order is not None
                assert stored_order.assignee_id == actors["staff"].actor_id
                assert stored_order.closed_at == close_time
