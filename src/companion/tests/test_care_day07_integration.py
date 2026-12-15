"""G3: doctor plan -> scheduler -> call -> authenticated confirmation -> family report."""

import os
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from companion import main
from companion.care.api import PlanIn
from companion.care.scheduler import run_once
from companion.care.signaling_publisher import SignalingCallPublisher
from companion.care.sql_plans import SqlPlans
from companion.contracts.events import CallRequested
from companion.contracts.ports import AuthContext
from companion.domain import models
from companion.platform.db_store import SqlPlatformRepository
from companion.tests.test_care_day05_postgres import START, ScopedReminderRepository
from companion.tests.test_care_reminder_timeline import FakeClock


async def test_bound_device_receives_one_snapshot_for_doctor_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Requires migrated PostgreSQL TEST_DATABASE_URL")
    engine = create_async_engine(url)
    try:
        async with engine.connect() as connection:
            # Repository commits release savepoints. Closing the connection rolls back the fixture.
            await connection.begin()
            sessions = async_sessionmaker(
                connection, expire_on_commit=False, join_transaction_mode="create_savepoint"
            )
            platform = SqlPlatformRepository(sessions)
            seed = uuid4().hex
            elder, room, building, device = (f"{seed}_{key}" for key in ("e", "r", "b", "d"))
            doctor = AuthContext(actor_id=seed + "_md", role="doctor", identity_mode="generic")
            staff = AuthContext(actor_id=seed + "_staff", role="staff", identity_mode="generic")
            family = AuthContext(
                actor_id=seed + "_family", role="family", elder_id=elder, identity_mode="verified"
            )
            async with sessions.begin() as session:
                session.add(models.Elder(elder_id=elder, display_name="教学长者"))
                session.add(models.Room(room_id=room, building_id=building))
                await session.flush()
                session.add(models.Device(device_id=device, room_id=room))
                await session.flush()
                session.add_all(
                    [
                        models.DeviceBinding(
                            device_id=device, room_id=room, bed_no=1, elder_id=elder
                        ),
                        models.AccessBinding(
                            binding_id=seed + "_3",
                            actor_id=family.actor_id,
                            role="family",
                            elder_id=elder,
                        ),
                        models.AccessBinding(
                            binding_id=seed + "_1",
                            actor_id=doctor.actor_id,
                            role="doctor",
                            elder_id=elder,
                        ),
                        models.AccessBinding(
                            binding_id=seed + "_2",
                            actor_id=staff.actor_id,
                            role="staff",
                            building_id=building,
                        ),
                    ]
                )
            assert await platform.has_building_access(staff.actor_id, building)
            plans = SqlPlans(sessions, platform.active_elder_scope)
            body = PlanIn(
                medication_label="教学用药 A",
                schedule_times=["08:00", "20:00"],
                starts_on=START.date(),
            )
            plan = await plans.create_plan(doctor, elder, body)
            repo = ScopedReminderRepository(sessions, plan.plan_id)
            sent: list[CallRequested] = []

            async def capture(target: str, event: dict[str, Any]) -> bool:
                assert target == device
                sent.append(CallRequested.model_validate(event))
                return True

            clock = FakeClock(START)

            async def tick(offset: int, expected_calls: int) -> None:
                clock.now = START + timedelta(seconds=offset)
                await run_once(
                    clock=lambda: clock.now,
                    repository=repo,
                    resolve_device=platform.device_of_elder,
                    resolve_building=platform.building_of_elder,
                    call_validity=timedelta(minutes=5),
                    outbox=repo,
                    publisher=SignalingCallPublisher(capture),
                    trace_id=seed,
                )
                assert len(sent) == expected_calls

            await tick(-1, 0)
            await tick(0, 1)
            await tick(0, 1)
            (reminder,) = await repo.list_waiting_reminders()
            (event,) = sent
            payload = event.payload
            assert payload.device_id == device and payload.purpose == "medication"
            assert payload.reference_id == reminder.reminder_id
            assert payload.plan_id == plan.plan_id
            assert payload.medication_label == body.medication_label
            assert payload.schedule_times == body.schedule_times
            async with sessions() as session:
                row = await session.scalar(
                    select(models.CareCallOutbox).where(
                        models.CareCallOutbox.call_id == payload.call_id
                    )
                )
                assert row is not None and row.published_at is not None
                assert row.event_body == event.model_dump(mode="json")

            settings = main.get_settings().model_copy(
                update={"database_url": url, "platform_store": "db", "tts_adapter": "mock"}
            )
            monkeypatch.setattr(main, "get_settings", lambda: settings)
            monkeypatch.setattr(main, "create_session_factory", lambda engine: sessions)
            monkeypatch.setattr(main, "_speech", None)
            monkeypatch.setattr(main, "_now_utc", lambda: clock.now)
            actor = AuthContext(
                actor_id=device,
                role="device",
                device_id=device,
                room_id=room,
                elder_id=elder,
                identity_mode="verified",
                binding_version=1,
            )
            token, _ = await platform.create_session(actor)
            family_token, _ = await platform.create_session(family)
            app = main.create_app(authorizer=main._default_authorizer)
            async with (
                app.router.lifespan_context(app),
                AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client,
            ):
                path = f"/api/v1/elders/{elder}/medications/{plan.plan_id}/confirm"
                headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": seed}
                body_in = {
                    "thread_id": "med-" + payload.call_id,
                    "reminder_id": reminder.reminder_id,
                    "result": "confirmed",
                }
                forged = await client.post(
                    path, headers=headers, json={**body_in, "thread_id": "thread-" + seed}
                )
                assert forged.status_code == 403
                wrong_purpose = await client.post(
                    "/api/v1/health-records",
                    headers=headers,
                    json={"thread_id": body_in["thread_id"], "systolic": 160},
                )
                assert wrong_purpose.status_code == 403
                health = await client.post("/api/v1/health-sessions", headers=headers)
                assert health.status_code == 200, health.text
                for change in (
                    {"thread_id": health.json()["data"]["thread_id"]},
                    {"thread_id": "med-" + seed},
                    {"reminder_id": seed},
                ):
                    denied = await client.post(path, headers=headers, json={**body_in, **change})
                    assert denied.status_code == 403
                generic = actor.model_copy(update={"elder_id": None, "identity_mode": "generic"})
                generic_token, _ = await platform.create_session(generic)
                denied = await client.post(
                    path,
                    json=body_in,
                    headers={**headers, "Authorization": f"Bearer {generic_token}"},
                )
                assert denied.status_code == 403
                assert len(await repo.list_waiting_reminders()) == 1
                first = await client.post(path, headers=headers, json=body_in)
                assert first.status_code == 200, first.text
                assert first.json()["data"]["state"] == "confirmed"
                replay = await client.post(path, headers=headers, json=body_in)
                assert replay.json()["data"] == first.json()["data"]
                conflict = await client.post(
                    path, headers=headers, json={**body_in, "result": "refused"}
                )
                assert conflict.status_code == 409
                for offset in (300, 600, 900):
                    await tick(offset, 1)
                report = await client.get(
                    "/api/v1/family/reports/daily",
                    headers={"Authorization": f"Bearer {family_token}"},
                    params={"elder_id": elder, "business_date": START.date().isoformat()},
                )
                assert report.json()["data"]["summary"] == "今日有 1 条生活记录。长者自述已服。"
                async with sessions.begin() as session:
                    receipts = await session.scalars(
                        select(models.CareIdempotencyReceipt).where(
                            models.CareIdempotencyReceipt.target_id == reminder.reminder_id
                        )
                    )
                    assert len(receipts.all()) == 1
                    assert (
                        await session.scalar(
                            select(models.WorkOrder).where(models.WorkOrder.elder_id == elder)
                        )
                        is None
                    )
                    thread = await session.get(models.ConversationThread, body_in["thread_id"])
                    assert thread is not None
                    thread.ended_at = clock.now
                assert (await client.post(path, headers=headers, json=body_in)).status_code == 403
    finally:
        await engine.dispose()
