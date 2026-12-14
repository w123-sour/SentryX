"""Medication plans, health capture, and device work orders on the PostgreSQL care port."""

# mypy: disable-error-code="attr-defined"

import os
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from companion.care.api import (
    ChangeList,
    HealthIn,
    HealthList,
    HealthReview,
    OrderIn,
    PlanIn,
    PlanList,
    PlanPatch,
)
from companion.care.sql_port import PostgresCareWrites
from companion.contracts.ports import AuthContext
from companion.domain.models import (
    AccessBinding,
    CareIdempotencyReceipt,
    Device,
    DeviceBinding,
    Elder,
    HealthRecord,
    MedicationPlan,
    Room,
    WorkOrder,
)
from companion.platform.db_store import SqlPlatformRepository
from companion.platform.http import ContractError


def _clock() -> datetime:
    return datetime(2026, 12, 8, 1, 0, tzinfo=UTC)


async def test_care_plan_health_and_order_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    database = os.getenv("TEST_DATABASE_URL")
    if not database:
        pytest.skip("TEST_DATABASE_URL must point to a migrated PostgreSQL test database")
    seed = uuid4().hex
    elder_a, elder_b = seed + "-a", seed + "-b"
    building_a = seed + "-ba"
    room_a = seed + "-ra"
    device_id = seed + "-dev"
    doctor_id, staff_id = seed + "-doc", seed + "-staff"
    monkeypatch.setenv("DATABASE_URL", database)
    from companion.config import get_settings

    get_settings.cache_clear()
    engine = create_async_engine(database)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    repo = SqlPlatformRepository(sessions)

    async def authorize_building(actor: AuthContext, building_id: str) -> bool:
        return await repo.has_building_access(actor.actor_id, building_id)

    ports = PostgresCareWrites(
        sessions,
        clock=_clock,
        resolve_building=repo.building_of_elder,
        authorize_thread=lambda thread_id, actor: _always_true(),
        authorize_elder=lambda actor, elder_id: _always_true(),
        authorize_building=authorize_building,
        work_order_scope=repo.active_work_order_scope,
        elder_scope=repo.active_elder_scope,
        building_of_room=repo.building_of_room,
    )
    doctor = AuthContext(actor_id=doctor_id, role="doctor", identity_mode="generic")
    staff = AuthContext(actor_id=staff_id, role="staff", identity_mode="generic")
    device = AuthContext(
        actor_id=device_id,
        role="device",
        device_id=device_id,
        room_id=room_a,
        elder_id=elder_a,
        identity_mode="verified",
    )
    generic = AuthContext(
        actor_id=device_id,
        role="device",
        device_id=device_id,
        identity_mode="generic",
    )

    try:
        async with sessions.begin() as session:
            session.add_all([Elder(elder_id=elder_a), Elder(elder_id=elder_b)])
            await session.flush()
            session.add_all(
                [
                    Room(room_id=room_a, building_id=building_a),
                ]
            )
            await session.flush()
            session.add_all(
                [
                    Device(device_id=device_id, room_id=room_a),
                ]
            )
            await session.flush()
            session.add(
                DeviceBinding(device_id=device_id, room_id=room_a, bed_no=1, elder_id=elder_a)
            )
            session.add_all(
                [
                    AccessBinding(
                        binding_id=seed + "-staff-binding",
                        actor_id=staff_id,
                        role="staff",
                        building_id=building_a,
                    ),
                    AccessBinding(
                        binding_id=seed + "-doctor-binding",
                        actor_id=doctor_id,
                        role="doctor",
                        elder_id=elder_a,
                    ),
                ]
            )
            session.add(
                MedicationPlan(
                    plan_id=seed + "-plan",
                    elder_id=elder_b,
                    drug_name="硝苯地平",
                    dose="1片",
                    schedule={"times": ["08:00"]},
                    medication_label="硝苯地平",
                    schedule_times=["08:00"],
                    starts_on=date(2026, 12, 1),
                    status="active",
                    version=1,
                )
            )

        created = await ports.execute(
            "create_plan",
            doctor,
            {
                "elder_id": elder_a,
                "body": PlanIn(
                    medication_label="二甲双胍",
                    schedule_times=["08:00", "20:00"],
                    starts_on=date(2026, 12, 1),
                ),
            },
        )
        assert created.elder_id == elder_a and created.version == 1

        listed = await ports.execute(
            "list_plans", staff, {"elder_id": elder_a, "filters": PlanList()}
        )
        assert [plan.plan_id for plan in listed.items] == [created.plan_id]
        # 跨楼栋：staff 只看得到自己楼栋的长者，楼栋外的计划在 SQL 层被过滤掉。
        outside = await ports.execute(
            "list_plans", staff, {"elder_id": elder_b, "filters": PlanList()}
        )
        assert outside.items == [] and outside.total == 0

        with pytest.raises(ContractError) as stale:
            await ports.execute(
                "update_plan",
                doctor,
                {
                    "elder_id": elder_a,
                    "plan_id": created.plan_id,
                    "body": PlanPatch(expected_version=9, status="inactive"),
                },
            )
        assert stale.value.status_code == 409
        assert stale.value.code == "VERSION_CONFLICT"

        updated = await ports.execute(
            "update_plan",
            doctor,
            {
                "elder_id": elder_a,
                "plan_id": created.plan_id,
                "body": PlanPatch(expected_version=1, status="inactive"),
            },
        )
        assert updated.version == 2 and updated.status == "inactive"

        with pytest.raises(ContractError) as unauthorized:
            await ports.execute(
                "create_plan",
                staff,
                {
                    "elder_id": elder_a,
                    "body": PlanIn(
                        medication_label="阿司匹林",
                        schedule_times=["08:00"],
                        starts_on=date(2026, 12, 1),
                    ),
                },
            )
        assert unauthorized.value.status_code == 403

        changes = await ports.execute("list_plan_changes", doctor, {"filters": ChangeList()})
        assert changes.total == 0

        red = await ports.execute(
            "record_health",
            device,
            {
                "body": HealthIn(
                    thread_id=seed + "-t1", systolic=185, diastolic=95, chief_complaint="头晕"
                )
            },
        )
        assert red.grade == "red" and red.review_state == "pending_doctor"
        assert red.matched_rules == ["systolic_ge_180"]

        yellow = await ports.execute(
            "record_health",
            device,
            {"body": HealthIn(thread_id=seed + "-t2", systolic=170, diastolic=88)},
        )
        assert yellow.grade == "yellow" and yellow.review_state == "pending_staff"

        undetermined = await ports.execute(
            "record_health",
            device,
            {"body": HealthIn(thread_id=seed + "-t3", sleep_hours=6.5)},
        )
        assert undetermined.grade == "undetermined"
        assert undetermined.missing_fields == [
            "systolic",
            "diastolic",
            "mood",
            "chief_complaint",
        ]
        # 黄色事项必须落到内部工单，供护工复核；绿色不建单。
        assert yellow.order_id is not None and red.order_id is not None
        assert undetermined.order_id is None

        with pytest.raises(ContractError) as generic_denied:
            await ports.execute(
                "record_health",
                generic,
                {"body": HealthIn(thread_id=seed + "-t4", systolic=120)},
            )
        assert generic_denied.value.status_code == 403

        escalate = HealthReview(thread_id=seed + "-t2", decision="escalate", note="建议医生复核")
        reviewed = await ports.execute(
            "review_health",
            staff,
            {"body": escalate, "idempotency_key": seed + "-review"},
        )
        assert reviewed.review_state == "pending_doctor"
        replay = await ports.execute(
            "review_health",
            staff,
            {"body": escalate, "idempotency_key": seed + "-review"},
        )
        assert replay == reviewed

        records = await ports.execute(
            "list_health_records",
            doctor,
            {"elder_id": elder_a, "filters": HealthList(grade="red")},
        )
        assert [record.record_id for record in records.items] == [red.record_id]

        with pytest.raises(ContractError) as staff_reads:
            await ports.execute(
                "list_health_records",
                staff,
                {"elder_id": elder_a, "filters": HealthList()},
            )
        assert staff_reads.value.status_code == 403

        order_body = OrderIn(
            source_event_id=seed + "-event",
            kind="help_request",
            detail="想请人帮忙拿水",
        )
        order = await ports.execute("create_work_order", device, {"body": order_body})
        assert order.elder_id == elder_a and order.building_id == building_a
        again = await ports.execute("create_work_order", device, {"body": order_body})
        assert again.order_id == order.order_id

        with pytest.raises(ContractError) as staff_creates:
            await ports.execute("create_work_order", staff, {"body": order_body})
        assert staff_creates.value.status_code == 403
        with pytest.raises(ContractError) as generic_creates:
            await ports.execute("create_work_order", generic, {"body": order_body})
        assert generic_creates.value.status_code == 403
    finally:
        async with sessions.begin() as session:
            actors = (doctor_id, staff_id)
            await session.execute(
                delete(CareIdempotencyReceipt).where(
                    CareIdempotencyReceipt.actor_id.in_((*actors, device_id))
                )
            )
            await session.execute(
                delete(HealthRecord).where(HealthRecord.elder_id.in_((elder_a, elder_b)))
            )
            await session.execute(
                delete(WorkOrder).where(WorkOrder.elder_id.in_((elder_a, elder_b)))
            )
            await session.execute(
                delete(MedicationPlan).where(MedicationPlan.elder_id.in_((elder_a, elder_b)))
            )
            await session.execute(
                delete(AccessBinding).where(AccessBinding.actor_id.in_((*actors, device_id)))
            )
            await session.execute(delete(DeviceBinding).where(DeviceBinding.device_id == device_id))
            await session.execute(delete(Device).where(Device.device_id == device_id))
            await session.execute(delete(Room).where(Room.room_id == room_a))
            await session.execute(delete(Elder).where(Elder.elder_id.in_((elder_a, elder_b))))
        get_settings.cache_clear()
        await engine.dispose()


async def _always_true() -> bool:
    return True
