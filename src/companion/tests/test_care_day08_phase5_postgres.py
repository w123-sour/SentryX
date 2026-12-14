"""Day08 phase 5: health triage, help orders, review roles, and simulated hospital."""

# mypy: disable-error-code="attr-defined"

import asyncio
import os
from datetime import UTC, datetime
from typing import Literal
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from companion.care.api import (
    Claim,
    Close,
    HealthIn,
    HealthList,
    HealthReview,
    Order,
    OrderIn,
)
from companion.care.api import (
    HealthRecord as HealthRecordOut,
)
from companion.care.sql_port import PostgresCareWrites
from companion.contracts.ports import AuthContext
from companion.domain.models import (
    AccessBinding,
    CareIdempotencyReceipt,
    Device,
    DeviceBinding,
    Elder,
    Room,
    WorkOrder,
)
from companion.domain.models import (
    HealthRecord as HealthRecordRow,
)
from companion.platform.db_store import SqlPlatformRepository
from companion.platform.http import ContractError

NOW = datetime(2026, 12, 14, 1, 0, tzinfo=UTC)
HOSPITAL_ACTOR = "simulated_hospital"
Decision = Literal["confirm", "dismiss", "follow_up", "escalate"]


class CountingHospital:
    """可计数、可注入失败的模拟医院；禁止连接真实医院。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []
        self.fail = False

    async def submit(self, *, elder_id: str, record_id: str, note: str) -> str:
        if self.fail:
            raise ConnectionError("模拟医院不可达")
        receipt = f"SIMHOSP-{len(self.calls) + 1:04d}"
        self.calls.append(
            {"elder_id": elder_id, "record_id": record_id, "note": note, "receipt": receipt}
        )
        return receipt

    def for_record(self, record_id: str) -> list[dict[str, str]]:
        return [call for call in self.calls if call["record_id"] == record_id]


async def test_care_day08_health_help_and_review(monkeypatch: pytest.MonkeyPatch) -> None:
    database = os.getenv("TEST_DATABASE_URL")
    if not database:
        pytest.skip("TEST_DATABASE_URL must point to a migrated PostgreSQL test database")
    seed = uuid4().hex
    elder_a, elder_b = seed + "-a", seed + "-b"
    building_a, building_b = seed + "-ba", seed + "-bb"
    room_a = seed + "-ra"
    device_id = seed + "-dev"
    doctor_id, other_doctor = seed + "-doc", seed + "-doc2"
    staff_id, other_staff = seed + "-staff", seed + "-staff2"
    family_id, operator_id = seed + "-family", seed + "-operator"
    monkeypatch.setenv("DATABASE_URL", database)
    from companion.config import get_settings

    get_settings.cache_clear()
    engine = create_async_engine(database)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    repo = SqlPlatformRepository(sessions)
    hospital = CountingHospital()

    async def authorize_building(actor: AuthContext, building_id: str) -> bool:
        return await repo.has_building_access(actor.actor_id, building_id)

    ports = PostgresCareWrites(
        sessions,
        clock=lambda: NOW,
        resolve_building=repo.building_of_elder,
        authorize_thread=lambda thread_id, actor: _always_true(),
        authorize_elder=lambda actor, elder_id: _always_true(),
        authorize_building=authorize_building,
        work_order_scope=repo.active_work_order_scope,
        elder_scope=repo.active_elder_scope,
        building_of_room=repo.building_of_room,
        hospital=hospital,
    )
    doctor = AuthContext(actor_id=doctor_id, role="doctor", identity_mode="generic")
    outside_doctor = AuthContext(actor_id=other_doctor, role="doctor", identity_mode="generic")
    staff = AuthContext(actor_id=staff_id, role="staff", identity_mode="generic")
    outside_staff = AuthContext(actor_id=other_staff, role="staff", identity_mode="generic")
    family = AuthContext(actor_id=family_id, role="family", identity_mode="generic")
    operator = AuthContext(actor_id=operator_id, role="operator", identity_mode="generic")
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
        room_id=room_a,
        identity_mode="generic",
    )

    async def record(thread: str, **fields: object) -> HealthRecordOut:
        body = HealthIn.model_validate({"thread_id": thread, **fields})
        result = await ports.execute("record_health", device, {"body": body})
        assert isinstance(result, HealthRecordOut)
        return result

    async def review(
        actor: AuthContext, thread: str, decision: Decision, note: str, key: str
    ) -> HealthRecordOut:
        result = await ports.execute(
            "review_health",
            actor,
            {
                "body": HealthReview(thread_id=thread, decision=decision, note=note),
                "idempotency_key": key,
            },
        )
        assert isinstance(result, HealthRecordOut)
        return result

    async def order_count(source_event_id: str) -> int:
        async with sessions() as session:
            total = await session.scalar(
                select(func.count())
                .select_from(WorkOrder)
                .where(WorkOrder.source_event_id == source_event_id)
            )
        return int(total or 0)

    try:
        async with sessions.begin() as session:
            session.add_all([Elder(elder_id=elder_a), Elder(elder_id=elder_b)])
            await session.flush()
            session.add(Room(room_id=room_a, building_id=building_a))
            await session.flush()
            session.add(Device(device_id=device_id, room_id=room_a))
            await session.flush()
            session.add(
                DeviceBinding(device_id=device_id, room_id=room_a, bed_no=1, elder_id=elder_a)
            )
            session.add_all(
                [
                    AccessBinding(
                        binding_id=seed + "-staff-a",
                        actor_id=staff_id,
                        role="staff",
                        building_id=building_a,
                    ),
                    AccessBinding(
                        binding_id=seed + "-staff-b",
                        actor_id=other_staff,
                        role="staff",
                        building_id=building_b,
                    ),
                    AccessBinding(
                        binding_id=seed + "-doc-a",
                        actor_id=doctor_id,
                        role="doctor",
                        elder_id=elder_a,
                    ),
                    AccessBinding(
                        binding_id=seed + "-doc-b",
                        actor_id=other_doctor,
                        role="doctor",
                        elder_id=elder_b,
                    ),
                ]
            )

        # ---- E15 分级边界：夹具只给原始值，分级由实际代码计算 ----
        def vitals(
            systolic: int, diastolic: int, complaint: str = "无不适", sleep: float = 7
        ) -> dict[str, object]:
            return {
                "systolic": systolic,
                "diastolic": diastolic,
                "sleep_hours": sleep,
                "mood": "平稳",
                "chief_complaint": complaint,
            }

        cases: list[tuple[str, dict[str, object], str, str, list[str], str]] = [
            ("sys159", vitals(159, 90), "green", "none", [], "none"),
            ("sys160", vitals(160, 90), "yellow", "pending_staff", [], "systolic_160_179"),
            ("sys179", vitals(179, 95), "yellow", "pending_staff", [], "systolic_160_179"),
            ("sys180", vitals(180, 100), "red", "pending_doctor", [], "systolic_ge_180"),
            (
                "no-bp",
                {"sleep_hours": 7, "mood": "平稳"},
                "undetermined",
                "none",
                ["systolic", "diastolic", "chief_complaint"],
                "none",
            ),
            (
                "no-bp-chest",
                {"chief_complaint": "胸痛"},
                "red",
                "pending_doctor",
                ["systolic", "diastolic", "sleep_hours", "mood"],
                "red_complaint",
            ),
            (
                "sys159-chest",
                {"systolic": 159, "diastolic": 90, "chief_complaint": "胸痛"},
                "red",
                "pending_doctor",
                ["sleep_hours", "mood"],
                "red_complaint",
            ),
            (
                "sys159-negated",
                vitals(159, 90, "没有胸痛"),
                "green",
                "none",
                [],
                "none",
            ),
            (
                "sys160-negated",
                vitals(160, 90, "没有明显的胸痛"),
                "yellow",
                "pending_staff",
                [],
                "systolic_160_179",
            ),
            (
                "sys159-still-chest",
                vitals(159, 90, "没有好转，还是胸痛"),
                "red",
                "pending_doctor",
                [],
                "red_complaint",
            ),
        ]
        recorded: dict[str, HealthRecordOut] = {}
        for name, fields, grade, state, missing, rule in cases:
            rec = await record(seed + "-" + name, **fields)
            recorded[name] = rec
            assert (rec.grade, rec.review_state) == (grade, state), name
            assert rec.missing_fields == missing, name
            expected_orders = 0 if state == "none" else 1
            assert await order_count(f"health_{rec.record_id}") == expected_orders, name
            if expected_orders:
                assert rec.order_id is not None, name
            else:
                assert rec.order_id is None, name
            if rule == "none":
                assert rec.matched_rules == [], name
            else:
                assert rec.matched_rules == [rule], name

        # 红色事项的工单必须落在本人楼栋，类型为健康告警，且关闭工单不等于复核。
        async with sessions() as session:
            alert = await session.scalar(
                select(WorkOrder).where(
                    WorkOrder.source_event_id == f"health_{recorded['sys180'].record_id}"
                )
            )
        assert alert is not None
        assert (alert.type, alert.building_id, alert.status) == ("health_alert", building_a, "open")
        claimed = await ports.execute(
            "claim_work_order",
            staff,
            {
                "order_id": alert.order_id,
                "body": Claim(expected_version=1),
                "idempotency_key": seed + "-claim",
            },
        )
        assert isinstance(claimed, Order) and claimed.status == "in_progress"
        await ports.execute(
            "close_work_order",
            staff,
            {
                "order_id": alert.order_id,
                "body": Close(expected_version=2, resolution="已到房间查看，等待医生复核"),
                "idempotency_key": seed + "-close",
            },
        )
        async with sessions() as session:
            state_after_close = await session.scalar(
                select(HealthRecordRow.review_state).where(
                    HealthRecordRow.record_id == recorded["sys180"].record_id
                )
            )
        assert state_after_close == "pending_doctor"

        # 客户端不能自带分级或身份：多传字段直接 422，等级永远由服务端算。
        with pytest.raises(ValidationError):
            HealthIn.model_validate(
                {
                    "thread_id": seed + "-forged",
                    "systolic": 120,
                    "grade": "green",
                    "elder_id": elder_b,
                }
            )

        # ---- E11 角色与状态：未授权操作无写入、零模拟医院调用 ----
        yellow = await record(seed + "-yellow-review", systolic=170, diastolic=88)
        assert hospital.for_record(yellow.record_id) == []
        with pytest.raises(ContractError) as doctor_first:
            await review(
                doctor, seed + "-yellow-review", "confirm", "医生跳过黄色首审", seed + "-k1"
            )
        assert doctor_first.value.status_code == 403
        with pytest.raises(ContractError) as cross_staff:
            await review(
                outside_staff, seed + "-yellow-review", "confirm", "跨楼栋护工", seed + "-k2"
            )
        assert cross_staff.value.status_code == 403
        resolved_yellow = await review(
            staff, seed + "-yellow-review", "confirm", "已到房间确认", seed + "-k3"
        )
        assert resolved_yellow.review_state == "resolved"
        assert hospital.for_record(yellow.record_id) == []

        escalate = await record(seed + "-escalate", systolic=165, diastolic=92)
        to_doctor = await review(
            staff, seed + "-escalate", "escalate", "建议医生复核", seed + "-k4"
        )
        assert to_doctor.review_state == "pending_doctor"
        with pytest.raises(ContractError) as cross_doctor:
            await review(outside_doctor, seed + "-escalate", "confirm", "未绑定医生", seed + "-k5")
        assert cross_doctor.value.status_code == 403
        yellow_confirm = await review(
            doctor, seed + "-escalate", "confirm", "黄色转医生后复核", seed + "-k6"
        )
        assert yellow_confirm.review_state == "resolved"
        # 黄色即使转医生确认，也不产生模拟医院请求。
        assert hospital.for_record(escalate.record_id) == []

        red = await record(seed + "-red-review", systolic=185, diastolic=100)
        for actor, key, note in (
            (staff, seed + "-k7", "护工确认红色"),
            (family, seed + "-k8", "家属越权"),
            (operator, seed + "-k9", "运营越权"),
            (outside_doctor, seed + "-k10", "未绑定医生"),
        ):
            with pytest.raises(ContractError) as denied:
                await review(actor, seed + "-red-review", "confirm", note, key)
            assert denied.value.status_code == 403
        assert hospital.for_record(red.record_id) == []

        confirmed = await review(
            doctor, seed + "-red-review", "confirm", "已电话核实，建议就医", seed + "-k11"
        )
        assert confirmed.review_state == "resolved"
        assert confirmed.hospital_receipt is not None
        calls = hospital.for_record(red.record_id)
        assert len(calls) == 1 and calls[0]["receipt"] == confirmed.hospital_receipt

        replay = await review(
            doctor, seed + "-red-review", "confirm", "已电话核实，建议就医", seed + "-k11"
        )
        assert replay == confirmed
        assert len(hospital.for_record(red.record_id)) == 1
        with pytest.raises(ContractError) as changed:
            await review(doctor, seed + "-red-review", "dismiss", "同一键改内容", seed + "-k11")
        assert (changed.value.status_code, changed.value.code) == (409, "IDEMPOTENCY_CONFLICT")
        with pytest.raises(ContractError) as new_key:
            await review(doctor, seed + "-red-review", "confirm", "换键重复确认", seed + "-k12")
        assert new_key.value.status_code == 409
        assert len(hospital.for_record(red.record_id)) == 1

        # 医生趋势列表能取回关联工单和模拟医院回执。
        async with sessions() as session:
            receipt_state = await session.scalar(
                select(CareIdempotencyReceipt.response).where(
                    CareIdempotencyReceipt.operation == "hospital_request",
                    CareIdempotencyReceipt.target_id == red.record_id,
                )
            )
        assert receipt_state is not None and receipt_state["state"] == "sent"
        page = await ports.execute(
            "list_health_records",
            doctor,
            {"elder_id": elder_a, "filters": HealthList(limit=100)},
        )
        listed = next(item for item in page.items if item.record_id == red.record_id)
        assert listed.order_id is not None
        assert listed.hospital_receipt == confirmed.hospital_receipt

        # 同一 thread 先后两条记录：旧键重放只回原结果，不处理新事项。
        first = await record(seed + "-thread-reuse", systolic=170, diastolic=90)
        await review(staff, seed + "-thread-reuse", "confirm", "第一条归档", seed + "-k13")
        second = await record(seed + "-thread-reuse", systolic=185, diastolic=95)
        assert second.record_id != first.record_id
        old_replay = await review(
            staff, seed + "-thread-reuse", "confirm", "第一条归档", seed + "-k13"
        )
        assert old_replay.record_id == first.record_id
        async with sessions() as session:
            still_pending = await session.scalar(
                select(HealthRecordRow.review_state).where(
                    HealthRecordRow.record_id == second.record_id
                )
            )
        assert still_pending == "pending_doctor"
        await review(doctor, seed + "-thread-reuse", "confirm", "第二条红色复核", seed + "-k14")

        # 并发确认：只允许一个有效结论，模拟医院最多一次。
        concurrent = await record(seed + "-concurrent", systolic=190, diastolic=105)
        outcomes = await asyncio.gather(
            review(doctor, seed + "-concurrent", "confirm", "并发确认甲", seed + "-k15"),
            review(doctor, seed + "-concurrent", "confirm", "并发确认乙", seed + "-k16"),
            return_exceptions=True,
        )
        winners = [item for item in outcomes if isinstance(item, HealthRecordOut)]
        conflicts = [item for item in outcomes if isinstance(item, ContractError)]
        assert len(winners) == 1 and len(conflicts) == 1
        assert conflicts[0].status_code == 409
        assert len(hospital.for_record(concurrent.record_id)) == 1

        # 模拟医院失败：不得写成成功，重试后只有一次有效请求。
        failing = await record(seed + "-hospital-fail", systolic=181, diastolic=99)
        hospital.fail = True
        with pytest.raises(ContractError) as unavailable:
            await review(doctor, seed + "-hospital-fail", "confirm", "模拟失败", seed + "-k17")
        assert (unavailable.value.status_code, unavailable.value.code) == (
            502,
            "HOSPITAL_UNAVAILABLE",
        )
        async with sessions() as session:
            still_pending = await session.scalar(
                select(HealthRecordRow.review_state).where(
                    HealthRecordRow.record_id == failing.record_id
                )
            )
        assert still_pending == "pending_doctor"
        assert hospital.for_record(failing.record_id) == []
        hospital.fail = False
        retried = await review(
            doctor, seed + "-hospital-fail", "confirm", "恢复后重试", seed + "-k18"
        )
        assert retried.review_state == "resolved"
        assert len(hospital.for_record(failing.record_id)) == 1

        # 撤销绑定后按原键重放：先校验当前授权，不能读到原结果。
        revoked = await record(seed + "-revoked", systolic=183, diastolic=101)
        await review(doctor, seed + "-revoked", "confirm", "撤销前确认", seed + "-k19")
        async with sessions.begin() as session:
            binding = await session.scalar(
                select(AccessBinding).where(AccessBinding.actor_id == doctor_id)
            )
            assert binding is not None
            await session.delete(binding)
        with pytest.raises(ContractError) as revoked_replay:
            await review(doctor, seed + "-revoked", "confirm", "撤销前确认", seed + "-k19")
        assert revoked_replay.value.status_code == 403
        assert len(hospital.for_record(revoked.record_id)) == 1

        # ---- E10 通用求助：同一事件只建一单，身份未定时不猜测长者 ----
        help_body = OrderIn(source_event_id=seed + "-help", kind="help_request", detail="快来帮我")
        created = await ports.execute("create_work_order", device, {"body": help_body})
        repeated = await ports.execute("create_work_order", device, {"body": help_body})
        assert created.order_id == repeated.order_id
        assert await order_count(seed + "-help") == 1
        concurrent_help = OrderIn(
            source_event_id=seed + "-help-concurrent", kind="help_request", detail="同时按呼叫键"
        )
        pair = await asyncio.gather(
            ports.execute("create_work_order", device, {"body": concurrent_help}),
            ports.execute("create_work_order", device, {"body": concurrent_help}),
        )
        assert pair[0].order_id == pair[1].order_id
        assert await order_count(seed + "-help-concurrent") == 1
        with pytest.raises(ContractError) as unverified:
            await ports.execute(
                "create_work_order",
                generic,
                {
                    "body": OrderIn(
                        source_event_id=seed + "-help-generic",
                        kind="help_request",
                        detail="未确认身份求助",
                    )
                },
            )
        assert unverified.value.status_code == 403
        assert await order_count(seed + "-help-generic") == 0
    finally:
        async with sessions.begin() as session:
            await session.execute(
                delete(CareIdempotencyReceipt).where(
                    CareIdempotencyReceipt.actor_id.in_(
                        (
                            doctor_id,
                            other_doctor,
                            staff_id,
                            other_staff,
                            device_id,
                            HOSPITAL_ACTOR,
                        )
                    )
                )
            )
            await session.execute(
                delete(HealthRecordRow).where(HealthRecordRow.elder_id.in_((elder_a, elder_b)))
            )
            await session.execute(
                delete(WorkOrder).where(WorkOrder.elder_id.in_((elder_a, elder_b)))
            )
            await session.execute(
                delete(AccessBinding).where(
                    AccessBinding.actor_id.in_((staff_id, other_staff, doctor_id, other_doctor))
                )
            )
            await session.execute(delete(DeviceBinding).where(DeviceBinding.device_id == device_id))
            await session.execute(delete(Device).where(Device.device_id == device_id))
            await session.execute(delete(Room).where(Room.room_id == room_a))
            await session.execute(delete(Elder).where(Elder.elder_id.in_((elder_a, elder_b))))
        get_settings.cache_clear()
        await engine.dispose()


async def _always_true() -> bool:
    return True
