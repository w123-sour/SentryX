"""FR-10: real Care rows, family authorization and the database lifespan wiring."""

import os
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import delete

from companion import main
from companion.care.api import Confirmation, ConfirmIn
from companion.care.confirmation import ReminderConfirmationPort
from companion.care.daily_facts import SqlDailyFactsGateway
from companion.care.reminders import ensure_due_reminders
from companion.care.sql_reminders import PostgresReminderRepository
from companion.contracts.ports import AuthContext
from companion.domain import models
from companion.platform.db_store import SqlPlatformRepository
from companion.services.api import DailyReport
from companion.services.report import build_summary
from companion.tests.test_care_day05_postgres import (
    START,
    CareDatabase,
    ScopedReminderRepository,
    building,
    care_database,
    thread_allowed,
)


def test_large_report_preserves_follow_up_and_counts() -> None:
    facts = [{"summary_fragment": "长者自述已服。"}] * 150
    facts.append({"summary_fragment": "护工已完成人工跟进。"})
    assert (
        build_summary(facts) == "今日有 151 条生活记录。长者自述已服（150条）。护工已完成人工跟进。"
    )


@pytest.fixture
async def report_db() -> AsyncIterator[CareDatabase]:
    async with care_database() as db:
        sessions, elder, _ = db
        try:
            yield db
        finally:
            async with sessions.begin() as session:
                for model in (
                    models.PlatformSession,
                    models.DailyReport,
                    models.HealthRecord,
                    models.AccessBinding,
                ):
                    await session.execute(delete(model).where(model.elder_id == elder))


async def confirm(db: CareDatabase, result: Confirmation, key: str, now: datetime) -> None:
    sessions, elder, plan = db
    repo = ScopedReminderRepository(sessions, plan)
    (scheduled,) = await repo.list_plans_for_date(START.date())
    (reminder,) = await ensure_due_reminders(scheduled, START.date(), now=START, repository=repo)
    actor = AuthContext(
        actor_id=elder, device_id="pad", role="device", elder_id=elder, identity_mode="verified"
    )
    port = ReminderConfirmationPort(
        PostgresReminderRepository(sessions), lambda: now, building, thread_allowed
    )
    body = ConfirmIn(reminder_id=reminder.reminder_id, result=result, thread_id="authorized_thread")
    await port.confirm(body, elder, plan, actor, key)


async def test_database_lifespan_serves_confirmed_facts_and_rechecks_family(
    report_db: CareDatabase,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions, elder, _ = report_db
    settings = main.get_settings().model_copy(
        update={
            "platform_store": "db",
            "database_url": os.environ["TEST_DATABASE_URL"],
            "tts_adapter": "mock",
        }
    )
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "_speech", None)
    family = AuthContext(
        actor_id=uuid4().hex,
        role="family",
        elder_id=elder,
        identity_mode="verified",
    )
    async with sessions.begin() as session:
        session.add(
            models.AccessBinding(
                binding_id=uuid4().hex, actor_id=family.actor_id, role="family", elder_id=elder
            )
        )
    app = main.create_app(authorizer=main._default_authorizer)
    token, _ = await SqlPlatformRepository(sessions).create_session(family)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="https://test",
            headers={"Authorization": f"Bearer {token}"},
        ) as client,
    ):

        async def request(target: str) -> Response:
            return await client.get(
                "/api/v1/family/reports/daily",
                params={"elder_id": target, "business_date": START.date().isoformat()},
            )

        async def read() -> DailyReport:
            response = await request(elder)
            assert response.status_code == 200, response.text
            return DailyReport.model_validate(response.json()["data"])

        await confirm(report_db, "not_taken", "waiting", START)
        assert (await read()).status == "empty"
        await confirm(report_db, "confirmed", "taken", START + timedelta(minutes=1))
        first = await read()
        assert first.status == "ready" and first.report_version == 1
        assert first.summary == "今日有 1 条生活记录。长者自述已服。"
        await confirm(report_db, "confirmed", "taken", START + timedelta(minutes=2))
        assert await read() == first
        async with sessions.begin() as session:
            session.add(
                models.HealthRecord(
                    record_id=uuid4().hex,
                    elder_id=elder,
                    recorded_at=START,
                    chief_complaint="private",
                    review_state="pending_doctor",
                )
            )
        changed = await read()
        assert changed.report_version == 2
        assert (
            changed.summary == "今日有 2 条生活记录。已完成健康自报，待工作人员复核。长者自述已服。"
        )
        assert (await request(uuid4().hex)).status_code == 403
        async with sessions.begin() as session:
            await session.execute(
                delete(models.AccessBinding).where(models.AccessBinding.elder_id == elder)
            )
        assert (await request(elder)).status_code == 403


async def test_shanghai_day_privacy_and_isolation(report_db: CareDatabase) -> None:
    sessions, elder, _ = report_db
    gateway = SqlDailyFactsGateway(sessions)
    midnight = START - timedelta(hours=8)
    tomorrow = midnight + timedelta(days=1)
    async with care_database() as (_, other, _):
        async with sessions.begin() as session:
            for owner, at in ((elder, midnight), (elder, tomorrow), (other, START)):
                session.add(
                    models.HealthRecord(
                        record_id=uuid4().hex,
                        elder_id=owner,
                        recorded_at=at,
                        chief_complaint="private",
                        bp="131/82",
                        missing_fields=["sleep"],
                    )
                )
            for kind, status in (
                ("help_request", "closed"),
                ("identity_verify", "closed"),
                ("sensitive_event", "closed"),
                ("health_alert", "open"),
            ):
                session.add(
                    models.WorkOrder(
                        order_id=uuid4().hex,
                        elder_id=elder,
                        type=kind,
                        status=status,
                        detail="private",
                        resolution="private",
                        closed_at=START if status == "closed" else None,
                    )
                )
        try:
            facts = await gateway.daily_facts(elder, START.date())
            assert [f["kind"] for f in facts] == ["health", "follow_up"]
            assert [f["summary_fragment"] for f in facts] == [
                "已完成健康自报，部分项目缺项。",
                "护工已完成人工跟进。",
            ]
            assert facts[0]["occurred_at"] == "2026-12-06T16:00:00Z"
            assert all(
                set(f) == {"kind", "source_id", "occurred_at", "summary_fragment"} for f in facts
            )
            assert len(await gateway.daily_facts(elder, START.date() + timedelta(days=1))) == 1
        finally:
            async with sessions.begin() as session:
                await session.execute(
                    delete(models.HealthRecord).where(models.HealthRecord.elder_id == other)
                )


async def test_late_confirmation_repeated_across_midnight(report_db: CareDatabase) -> None:
    sessions, elder, _ = report_db
    gateway = SqlDailyFactsGateway(sessions)
    await confirm(report_db, "refused", "refuse", START)
    await confirm(report_db, "confirmed", "late", START + timedelta(minutes=30))
    await confirm(report_db, "confirmed", "again", START + timedelta(days=1))
    facts = await gateway.daily_facts(elder, START.date())
    assert [f["summary_fragment"] for f in facts] == ["用药提醒已转人工跟进。", "长者自述已服。"]
    assert facts[1]["occurred_at"] == "2026-12-07T00:30:00Z"
    assert await gateway.daily_facts(elder, START.date() + timedelta(days=1)) == []
