"""Measure M-08 over 15 real minutes in a rolled-back local test database."""

import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.engine import make_url

from companion.care.api import PlanIn
from companion.care.reminder_job import ReminderJob
from companion.care.sql_plans import SqlPlans
from companion.domain import models
from companion.platform.db_store import SqlPlatformRepository
from companion.tests.test_care_day05_postgres import RecordingPublisher, ScopedReminderRepository
from companion.tests.test_care_day07_phase3_postgres import (
    DATABASE,
    contexts,
    isolated_sessions,
    seed_platform,
)


def now() -> datetime:
    return datetime.now(UTC)


async def wait(target: datetime) -> None:
    await asyncio.sleep(max(0, (target - now()).total_seconds()))


async def measure() -> bool:
    url = make_url(DATABASE)
    if url.host not in ("localhost", "127.0.0.1") or url.database != "companion_test":
        raise ValueError("Set TEST_DATABASE_URL to local companion_test")
    async with isolated_sessions() as sessions:
        seed = await seed_platform(sessions, uuid4().hex)
        platform = SqlPlatformRepository(sessions)
        t = (now() + timedelta(seconds=65)).replace(second=0, microsecond=0)
        local = t.astimezone(timezone(timedelta(hours=8)))
        plan = await SqlPlans(sessions, platform.active_elder_scope).create_plan(
            contexts(seed)["doctor"],
            seed.elder,
            PlanIn(
                medication_label="M08",
                schedule_times=[local.strftime("%H:%M")],
                starts_on=local.date(),
            ),
        )
        repo = ScopedReminderRepository(sessions, plan.plan_id)
        pub = RecordingPublisher()
        pub.fail = False

        def job() -> ReminderJob:
            return ReminderJob(
                repo,
                repo,
                pub,
                platform.device_of_elder,
                platform.building_of_elder,
                now,
                timedelta(seconds=30),
                timedelta(minutes=5),
            )

        print("T", t.isoformat(), flush=True, file=sys.stderr)
        async with job().running():
            await wait(t + timedelta(seconds=365))
        restart = now()
        print("restart", restart.isoformat(), len(pub.calls), flush=True, file=sys.stderr)
        async with job().running():
            await wait(t + timedelta(seconds=905))
        async with sessions() as s:
            orders = (
                await s.scalars(
                    select(models.WorkOrder).where(models.WorkOrder.elder_id == seed.elder)
                )
            ).all()
            assert len(orders) == 1 and orders[0].type == "missed_dose"
            order = orders[0]
            assert len(pub.calls) == 3 and all(
                c.payload.reference_id == order.source_event_id for c in pub.calls
            )
            elapsed = (order.created_at - t).total_seconds()
            data = dict(
                mode=(
                    "wall clock, isolated PostgreSQL transaction, scheduler restart, "
                    "recording publisher without device response"
                ),
                scheduled_at=t.isoformat(),
                calls=[c.occurred_at.isoformat() for c in pub.calls],
                restart_at=restart.isoformat(),
                created_at=order.created_at.isoformat(),
                orders=len(orders),
                elapsed_seconds=elapsed,
                limit_seconds=900,
                within_limit=elapsed <= 900,
                early=elapsed < 900,
            )

            print(json.dumps(data, indent=2))
            return elapsed == 900


if __name__ == "__main__":
    raise SystemExit(0 if asyncio.run(measure()) else 1)
