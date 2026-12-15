"""F2/F3: real device thread authorization and nullable historical records."""

from uuid import uuid4

import pytest
from sqlalchemy import select

from companion.domain import models
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.db_store import SqlPlatformRepository
from companion.tests.test_care_day07_phase3_postgres import (
    DATABASE,
    START,
    FakeClock,
    care_app,
    care_port,
    contexts,
    headers,
    isolated_sessions,
    seed_platform,
    token_for,
)

pytestmark = pytest.mark.skipif(not DATABASE, reason="Requires migrated TEST_DATABASE_URL")


async def test_verified_health_session_without_dialogue(monkeypatch: pytest.MonkeyPatch) -> None:
    async with isolated_sessions() as sessions:
        seed = await seed_platform(sessions, uuid4().hex)
        other = await seed_platform(sessions, uuid4().hex)
        platform = SqlPlatformRepository(sessions)
        writes = care_port(sessions, platform, PlatformAuthorizer(platform), FakeClock(START))
        device = contexts(seed)["device"]
        own = headers(await token_for(platform, device))
        foreign = headers(await token_for(platform, contexts(other)["device"]))
        generic = device.model_copy(update={"identity_mode": "generic", "elder_id": None})
        unknown = headers(await token_for(platform, generic))
        doctor = headers(await token_for(platform, contexts(seed)["doctor"]))
        start = "/api/v1/health-sessions"
        records = "/api/v1/health-records"
        async with care_app(monkeypatch, sessions, platform, writes) as client:
            for forged in ("thread-unregistered", "health-unknown", "med-unknown"):
                denied = await client.post(records, headers=own, json={"thread_id": forged})
                assert denied.status_code == 403
            created = await client.post(start, headers=own)
            assert created.status_code == 200, created.text
            assert created.json()["data"]["elder_id"] == seed.elder
            thread = created.json()["data"]["thread_id"]
            assert thread.startswith("health-")
            assert await platform.owns_active_thread(thread, device)
            for unauthorized in (unknown, doctor):
                assert (await client.post(start, headers=unauthorized)).status_code == 403
            body = {"thread_id": thread, "systolic": 180}
            for unauthorized in (foreign, unknown):
                assert (
                    await client.post(records, headers=unauthorized, json=body)
                ).status_code == 403
            saved = await client.post(records, headers=own, json=body)
            assert saved.status_code == 200, saved.text
            data = saved.json()["data"]
            assert data["elder_id"] == seed.elder and data["thread_id"] == thread
            assert data["order_id"] and data["review_state"] == "pending_doctor"
            assert not await platform.owns_active_thread(thread, device)
            assert (await client.post(records, headers=own, json=body)).status_code == 403
            review = await client.post(
                "/api/v1/health/hitl/resume",
                headers={**doctor, "Idempotency-Key": "f2-review"},
                json={"thread_id": thread, "decision": "dismiss", "note": "教学复核"},
            )
            assert review.status_code == 200, review.text
            async with sessions() as session:
                rows = await session.scalars(
                    select(models.ConversationThread).where(
                        models.ConversationThread.device_id.in_([seed.device, other.device])
                    )
                )
                assert rows.one().thread_id == thread


async def test_doctor_list_legacy_null_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    async with isolated_sessions() as sessions:
        seed = await seed_platform(sessions, uuid4().hex)
        platform = SqlPlatformRepository(sessions)
        writes = care_port(sessions, platform, PlatformAuthorizer(platform), FakeClock(START))
        doctor = headers(await token_for(platform, contexts(seed)["doctor"]))
        device = headers(await token_for(platform, contexts(seed)["device"]))
        async with sessions.begin() as session:
            for thread in (None, "seed-demo-01"):
                session.add(
                    models.HealthRecord(
                        record_id=uuid4().hex,
                        elder_id=seed.elder,
                        thread_id=thread,
                        grade="yellow",
                        systolic=165,
                        diastolic=95,
                        review_state="none",
                    )
                )
        async with care_app(monkeypatch, sessions, platform, writes) as client:
            result = await client.get(f"/api/v1/elders/{seed.elder}/health-records", headers=doctor)
            assert result.status_code == 200, result.text
            items = result.json()["data"]["items"]
            assert {row["thread_id"] for row in items} == {None, "seed-demo-01"}
            for bad in (None, ""):
                invalid = await client.post(
                    "/api/v1/health-records", headers=device, json={"thread_id": bad}
                )
                assert invalid.status_code == 422
