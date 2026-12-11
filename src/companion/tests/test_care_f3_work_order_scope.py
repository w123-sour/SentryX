"""Care PostgreSQL work-order isolation through the production application assembly."""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete

from companion import main
from companion.care.api import OrderList
from companion.care.sql_port import PostgresCareWrites
from companion.care.sql_work_orders import PostgresWorkOrderRepository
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
from companion.platform.http import ContractError


async def test_production_orders_are_scoped_before_pagination_and_after_revocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database = os.getenv("TEST_DATABASE_URL")
    if not database:
        pytest.skip("TEST_DATABASE_URL must point to a migrated PostgreSQL test database")
    seed = uuid4().hex
    elder_a, elder_b = seed + "-ea", seed + "-eb"
    building_a, building_b = seed + "-ba", seed + "-bb"
    staff_id, doctor_id, family_id = seed + "-staff", seed + "-doctor", seed + "-family"
    staff_binding = seed + "-staff-binding"
    old, new, hidden = seed + "-old", seed + "-new", seed + "-hidden"
    now = datetime(2026, 12, 6, 16, tzinfo=UTC)  # 12-07 at midnight in Shanghai.
    monkeypatch.setenv("DATABASE_URL", database)
    monkeypatch.setenv("PLATFORM_STORE", "db")
    monkeypatch.setattr(main, "_speech", None)
    get_settings.cache_clear()

    def order(order_id: str, elder: str, building: str, created_at: datetime) -> WorkOrder:
        return WorkOrder(
            order_id=order_id,
            elder_id=elder,
            building_id=building,
            source_event_id=order_id,
            type="missed_dose",
            status="open",
            detail="Test reminder",
            created_at=created_at,
        )

    try:
        app = main.create_app(authorizer=main._default_authorizer)
        async with app.router.lifespan_context(app):
            assert isinstance(app.state.authorizer, PlatformAuthorizer)
            assert isinstance(app.state.domain_ports["care"], PostgresCareWrites)
            sessions = app.state.session_factory
            repo = SqlPlatformRepository(sessions)
            try:
                async with sessions.begin() as session:
                    session.add_all([Elder(elder_id=elder_a), Elder(elder_id=elder_b)])
                    await session.flush()
                    session.add_all(
                        [
                            order(old, elder_a, building_a, now - timedelta(seconds=1)),
                            order(new, elder_a, building_a, now),
                            order(hidden, elder_b, building_b, now + timedelta(seconds=1)),
                            AccessBinding(
                                binding_id=staff_binding,
                                actor_id=staff_id,
                                role="staff",
                                building_id=building_a,
                            ),
                            AccessBinding(
                                binding_id=seed + "-doctor-binding",
                                actor_id=doctor_id,
                                role="doctor",
                                elder_id=elder_b,
                            ),
                            AccessBinding(
                                binding_id=seed + "-family-binding",
                                actor_id=family_id,
                                role="family",
                                elder_id=elder_a,
                            ),
                        ]
                    )
                staff = AuthContext(actor_id=staff_id, role="staff", identity_mode="generic")
                doctor = AuthContext(actor_id=doctor_id, role="doctor", identity_mode="generic")
                family = AuthContext(actor_id=family_id, role="family", identity_mode="generic")
                device = AuthContext(
                    actor_id=seed + "-device",
                    role="device",
                    device_id=seed + "-device",
                    elder_id=elder_a,
                    identity_mode="verified",
                )
                staff_token, _ = await repo.create_session(staff)
                doctor_token, _ = await repo.create_session(doctor)
                family_token, _ = await repo.create_session(family)
                device_token, _ = await repo.create_session(device)

                path = "/api/v1/work-orders"
                staff_headers = {"Authorization": f"Bearer {staff_token}"}
                doctor_headers = {"Authorization": f"Bearer {doctor_token}"}
                family_headers = {"Authorization": f"Bearer {family_token}"}
                device_headers = {"Authorization": f"Bearer {device_token}"}
                async with AsyncClient(
                    transport=ASGITransport(app=app),
                    base_url="https://test",
                ) as client:
                    first = await client.get(path, params={"limit": 1}, headers=staff_headers)
                    assert first.status_code == 200, first.text
                    assert first.json()["data"]["total"] == 2
                    assert [row["order_id"] for row in first.json()["data"]["items"]] == [new]

                    outside = await client.get(path, params={"offset": 2}, headers=staff_headers)
                    assert outside.status_code == 200
                    assert outside.json()["data"]["items"] == []
                    assert outside.json()["data"]["total"] == 2

                    day = await client.get(
                        path,
                        params={"date_from": "2026-12-07", "date_to": "2026-12-07"},
                        headers=staff_headers,
                    )
                    assert day.status_code == 200
                    assert day.json()["data"]["total"] == 1
                    assert day.json()["data"]["items"][0]["order_id"] == new

                    own = await client.get(f"{path}/{new}", headers=staff_headers)
                    assert own.status_code == 200
                    assert own.json()["data"]["order_id"] == new
                    blocked = await client.get(f"{path}/{hidden}", headers=staff_headers)
                    missing = await client.get(f"{path}/{seed}-missing", headers=staff_headers)
                    assert blocked.status_code == missing.status_code == 403
                    assert blocked.json()["error"] == missing.json()["error"]
                    assert blocked.json()["data"] is None

                    doctor_list = await client.get(path, headers=doctor_headers)
                    assert doctor_list.status_code == 200
                    assert doctor_list.json()["data"]["total"] == 1
                    assert doctor_list.json()["data"]["items"][0]["order_id"] == hidden
                    assert (
                        await client.get(f"{path}/{new}", headers=doctor_headers)
                    ).status_code == 403

                    # 家属与长者本人都不读看板列表：角色闸门 403，SQL 口径同样 fail-closed。
                    for denied_headers in (family_headers, device_headers):
                        denied = await client.get(path, headers=denied_headers)
                        assert denied.status_code == 403
                        assert denied.json()["data"] is None
                        assert denied.json()["error"]["code"] == "FORBIDDEN"

                    # Stored family bindings cannot widen the contract inside the SQL scope either.
                    with pytest.raises(ContractError):
                        await PostgresWorkOrderRepository(sessions).list_orders(
                            family,
                            repo.active_work_order_scope(family),
                            OrderList(),
                        )

                    claim_headers = {**staff_headers, "Idempotency-Key": "test-claim"}
                    claim_body = {"expected_version": 1}
                    cross_claim = await client.post(
                        f"{path}/{hidden}/claim",
                        headers=claim_headers,
                        json=claim_body,
                    )
                    assert cross_claim.status_code == 403
                    claim = await client.post(
                        f"{path}/{new}/claim",
                        headers=claim_headers,
                        json=claim_body,
                    )
                    assert claim.status_code == 200
                    assert claim.json()["data"]["assignee_id"] == staff_id

                    await repo.revoke_access_binding(staff_binding)
                    empty = await client.get(path, headers=staff_headers)
                    assert empty.status_code == 200
                    assert empty.json()["data"]["total"] == 0
                    assert empty.json()["data"]["items"] == []
                    replay = await client.post(
                        f"{path}/{new}/claim",
                        headers=claim_headers,
                        json=claim_body,
                    )
                    assert replay.status_code == 403
                    assert (
                        await client.get(f"{path}/{new}", headers=staff_headers)
                    ).status_code == 403
            finally:
                async with sessions.begin() as session:
                    actors = (staff_id, doctor_id, family_id, device.actor_id)
                    await session.execute(
                        delete(CareIdempotencyReceipt).where(
                            CareIdempotencyReceipt.actor_id == staff_id,
                        )
                    )
                    await session.execute(
                        delete(PlatformSession).where(
                            PlatformSession.actor_id.in_(actors),
                        )
                    )
                    await session.execute(
                        delete(AccessBinding).where(AccessBinding.actor_id.in_(actors))
                    )
                    await session.execute(
                        delete(WorkOrder).where(WorkOrder.elder_id.in_((elder_a, elder_b)))
                    )
                    await session.execute(
                        delete(Elder).where(Elder.elder_id.in_((elder_a, elder_b)))
                    )
    finally:
        get_settings.cache_clear()
