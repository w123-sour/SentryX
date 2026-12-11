"""Close an assigned Care work order through the production application assembly."""

import os
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from companion import main
from companion.config import get_settings
from companion.contracts.ports import AuthContext
from companion.domain.models import (
    AccessBinding,
    CareIdempotencyReceipt,
    Elder,
    PlatformSession,
    WorkOrder,
)
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.db_store import SqlPlatformRepository

PATH = "/api/v1/work-orders"


async def test_close_requires_assignee_version_and_replays_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = os.getenv("TEST_DATABASE_URL")
    if not database:
        pytest.skip("TEST_DATABASE_URL must point to a migrated PostgreSQL test database")
    seed = uuid4().hex
    elder_id = seed + "-elder"
    building_id = seed + "-building"
    other_building = seed + "-other"
    staff_id, outside_staff, device_actor = seed + "-staff", seed + "-outside", seed + "-device"
    order_id = seed + "-order"
    monkeypatch.setenv("DATABASE_URL", database)
    monkeypatch.setenv("PLATFORM_STORE", "db")
    monkeypatch.setattr(main, "_speech", None)
    get_settings.cache_clear()

    try:
        app = main.create_app(authorizer=main._default_authorizer)
        async with app.router.lifespan_context(app):
            assert isinstance(app.state.authorizer, PlatformAuthorizer)
            sessions = app.state.session_factory
            repo = SqlPlatformRepository(sessions)
            try:
                async with sessions.begin() as session:
                    session.add(Elder(elder_id=elder_id))
                    await session.flush()
                    session.add(
                        WorkOrder(
                            order_id=order_id,
                            elder_id=elder_id,
                            building_id=building_id,
                            source_event_id=order_id,
                            type="missed_dose",
                            status="open",
                            detail="提醒未确认",
                            created_at=datetime(2026, 12, 7, 0, 0, tzinfo=UTC),
                        )
                    )
                    session.add_all(
                        [
                            AccessBinding(
                                binding_id=seed + "-staff-binding",
                                actor_id=staff_id,
                                role="staff",
                                building_id=building_id,
                            ),
                            AccessBinding(
                                binding_id=seed + "-outside-binding",
                                actor_id=outside_staff,
                                role="staff",
                                building_id=other_building,
                            ),
                        ]
                    )

                staff = AuthContext(actor_id=staff_id, role="staff", identity_mode="generic")
                outside = AuthContext(actor_id=outside_staff, role="staff", identity_mode="generic")
                device = AuthContext(
                    actor_id=device_actor,
                    role="device",
                    device_id=device_actor,
                    elder_id=elder_id,
                    identity_mode="verified",
                )
                staff_headers = {"Authorization": f"Bearer {(await repo.create_session(staff))[0]}"}
                outside_headers = {
                    "Authorization": f"Bearer {(await repo.create_session(outside))[0]}"
                }
                device_headers = {
                    "Authorization": f"Bearer {(await repo.create_session(device))[0]}"
                }
                order_path = f"{PATH}/{order_id}"

                async with AsyncClient(
                    transport=ASGITransport(app=app),
                    base_url="https://test",
                ) as client:
                    claimed = await client.post(
                        f"{order_path}/claim",
                        headers={**staff_headers, "Idempotency-Key": seed + "-claim"},
                        json={"expected_version": 1},
                    )
                    assert claimed.status_code == 200, claimed.text
                    assert claimed.json()["data"]["version"] == 2

                    device_close = await client.post(
                        f"{order_path}/close",
                        headers={**device_headers, "Idempotency-Key": seed + "-device"},
                        json={"expected_version": 2, "resolution": "已确认"},
                    )
                    assert device_close.status_code == 403

                    outside_close = await client.post(
                        f"{order_path}/close",
                        headers={**outside_headers, "Idempotency-Key": seed + "-outside"},
                        json={"expected_version": 2, "resolution": "已确认"},
                    )
                    assert outside_close.status_code == 403

                    stale = await client.post(
                        f"{order_path}/close",
                        headers={**staff_headers, "Idempotency-Key": seed + "-stale"},
                        json={"expected_version": 1, "resolution": "已确认"},
                    )
                    assert stale.status_code == 409
                    assert stale.json()["error"]["code"] == "STATE_CONFLICT"

                    missing = await client.post(
                        f"{PATH}/{seed}-missing/close",
                        headers={**staff_headers, "Idempotency-Key": seed + "-missing"},
                        json={"expected_version": 1, "resolution": "已确认"},
                    )
                    assert missing.status_code == 404

                    close_headers = {**staff_headers, "Idempotency-Key": seed + "-close"}
                    closed = await client.post(
                        f"{order_path}/close",
                        headers=close_headers,
                        json={"expected_version": 2, "resolution": "已电话确认并补服"},
                    )
                    assert closed.status_code == 200, closed.text
                    body = closed.json()["data"]
                    assert body["status"] == "closed"
                    assert body["resolution"] == "已电话确认并补服"
                    assert body["assignee_id"] == staff_id
                    assert body["closed_at"] is not None
                    assert body["version"] == 3

                    replay = await client.post(
                        f"{order_path}/close",
                        headers=close_headers,
                        json={"expected_version": 2, "resolution": "已电话确认并补服"},
                    )
                    assert replay.status_code == 200
                    assert replay.json()["data"] == body

                    conflict = await client.post(
                        f"{order_path}/close",
                        headers=close_headers,
                        json={"expected_version": 2, "resolution": "换了结论"},
                    )
                    assert conflict.status_code == 409
                    assert conflict.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"

                    again = await client.post(
                        f"{order_path}/close",
                        headers={**staff_headers, "Idempotency-Key": seed + "-again"},
                        json={"expected_version": 3, "resolution": "再次关闭"},
                    )
                    assert again.status_code == 409
                    assert again.json()["error"]["code"] == "STATE_CONFLICT"
            finally:
                async with sessions.begin() as session:
                    actors = (staff_id, outside_staff, device_actor)
                    await session.execute(
                        delete(CareIdempotencyReceipt).where(
                            CareIdempotencyReceipt.actor_id.in_(actors)
                        )
                    )
                    await session.execute(
                        delete(PlatformSession).where(PlatformSession.actor_id.in_(actors))
                    )
                    await session.execute(
                        delete(AccessBinding).where(AccessBinding.actor_id.in_(actors))
                    )
                    await session.execute(delete(WorkOrder).where(WorkOrder.elder_id == elder_id))
                    await session.execute(delete(Elder).where(Elder.elder_id == elder_id))
    finally:
        get_settings.cache_clear()
