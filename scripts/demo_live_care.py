"""演示用药计划灌库/激活/干净清理（教学演示专用，成员4 维护）。

与 seed_care_demo.py（家属日报冻结夹具）分工：本脚本只管**现场演示用药链路**——
- 灌库：2 条 medication_label 前缀「演示-」的计划，默认 **inactive**（防调度器自动外呼）；
- --activate：演示开场激活，调度器按 schedule_times 外呼；
- --cleanup：按外键顺序全清演示链：
  decision_logs → conversation_threads(med-<call_id>) → care_call_outbox → reminder_call_attempts
  → work_orders(missed_dose 且 source_event_id 指向演示提醒) → reminder_instances
  → medication_plan_changes → medication_plans；
  遗留 active 的「六样例-」计划默认只置 inactive（保留测试 fixture），--include-six 才连链删；
- --purge-frozen：连 seed_care_demo.py 灌的冻结四行一起清（按精确主键＋其派生提醒链），
  用于"演示后库回到教学种子态"的彻底收尾。
通话审计（call_records / help_request 工单）按保留规则不动。

用法：
    uv run --frozen python scripts/demo_live_care.py             # 灌库（inactive）
    uv run --frozen python scripts/demo_live_care.py --activate  # 演示开场
    uv run --frozen python scripts/demo_live_care.py --cleanup   # 收尾全清
    uv run --frozen python scripts/demo_live_care.py --cleanup --include-six --purge-frozen
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import date

from sqlalchemy import delete, select, update

from companion.config import get_settings
from companion.domain.models import (
    CareCallOutbox,
    ConversationThread,
    DecisionLog,
    HealthRecord,
    MedicationPlan,
    MedicationPlanChange,
    ReminderCallAttempt,
    ReminderInstance,
    WorkOrder,
)
from companion.infra.db import create_engine, create_session_factory

ELDER = "elder_demo_a"
PLAN_IDS = ("plan-demo-live-a1", "plan-demo-live-a2")
FROZEN_IDS = ("med_plan_demo_01", "reminder_demo_01", "health_demo_01", "follow_up_demo_01")


async def seed(session) -> None:
    today = date.today()
    plans = [
        MedicationPlan(
            plan_id=PLAN_IDS[0],
            elder_id=ELDER,
            drug_name="降压药（演示）",
            dose="1 片",
            schedule={"times": ["08:00", "20:00"]},
            start_date=today,
            medication_label="演示-降压药",
            schedule_times=["08:00", "20:00"],
            starts_on=today,
            status="inactive",
            version=1,
        ),
        MedicationPlan(
            plan_id=PLAN_IDS[1],
            elder_id=ELDER,
            drug_name="钙片（演示）",
            dose="1 片",
            schedule={"times": ["12:30"]},
            start_date=today,
            medication_label="演示-钙片",
            schedule_times=["12:30"],
            starts_on=today,
            status="inactive",
            version=1,
        ),
    ]
    added = 0
    for obj in plans:
        if await session.get(MedicationPlan, obj.plan_id) is None:
            session.add(obj)
            added += 1
    await session.commit()
    print(f"seed done: added={added}（演示计划默认 inactive，开场再 --activate）")


async def chain_delete(session, plan_ids: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    if not plan_ids:
        return counts
    rem_ids = (
        (
            await session.execute(
                select(ReminderInstance.reminder_id).where(ReminderInstance.plan_id.in_(plan_ids))
            )
        )
        .scalars()
        .all()
    )
    call_ids = (
        (
            await session.execute(
                select(ReminderCallAttempt.call_id).where(
                    ReminderCallAttempt.reminder_id.in_(rem_ids)
                )
            )
        )
        .scalars()
        .all()
        if rem_ids
        else []
    )
    if call_ids:
        thread_ids = ["med-" + c for c in call_ids]
        r = await session.execute(delete(DecisionLog).where(DecisionLog.thread_id.in_(thread_ids)))
        counts["decision_logs"] = r.rowcount
        r = await session.execute(
            delete(ConversationThread).where(ConversationThread.thread_id.in_(thread_ids))
        )
        counts["conversation_threads"] = r.rowcount
        r = await session.execute(
            delete(CareCallOutbox).where(CareCallOutbox.call_id.in_(call_ids))
        )
        counts["care_call_outbox"] = r.rowcount
    if rem_ids:
        r = await session.execute(
            delete(ReminderCallAttempt).where(ReminderCallAttempt.reminder_id.in_(rem_ids))
        )
        counts["reminder_call_attempts"] = r.rowcount
        r = await session.execute(
            delete(WorkOrder).where(
                WorkOrder.type == "missed_dose", WorkOrder.source_event_id.in_(rem_ids)
            )
        )
        counts["work_orders_missed_dose"] = r.rowcount
        r = await session.execute(
            delete(ReminderInstance).where(ReminderInstance.reminder_id.in_(rem_ids))
        )
        counts["reminder_instances"] = r.rowcount
    r = await session.execute(
        delete(MedicationPlanChange).where(MedicationPlanChange.plan_id.in_(plan_ids))
    )
    counts["medication_plan_changes"] = r.rowcount
    r = await session.execute(delete(MedicationPlan).where(MedicationPlan.plan_id.in_(plan_ids)))
    counts["medication_plans"] = r.rowcount
    return counts


async def cleanup(session, include_six: bool, purge_frozen: bool) -> None:
    total: dict[str, int] = {}
    labels = ["演示%"]
    if include_six:
        labels.append("六样例%")
    for label in labels:
        ids = (
            (
                await session.execute(
                    select(MedicationPlan.plan_id).where(
                        MedicationPlan.medication_label.like(label)
                    )
                )
            )
            .scalars()
            .all()
        )
        for k, v in (await chain_delete(session, ids)).items():
            total[k] = total.get(k, 0) + v
    if purge_frozen:
        for k, v in (await chain_delete(session, [FROZEN_IDS[0]])).items():
            total[k] = total.get(k, 0) + v
        r = await session.execute(
            delete(HealthRecord).where(HealthRecord.record_id == FROZEN_IDS[2])
        )
        total["health_records_frozen"] = r.rowcount
        r = await session.execute(delete(WorkOrder).where(WorkOrder.order_id == FROZEN_IDS[3]))
        total["work_orders_frozen"] = r.rowcount
    if not include_six:
        r = await session.execute(
            update(MedicationPlan)
            .where(
                MedicationPlan.medication_label.like("六样例%"), MedicationPlan.status == "active"
            )
            .values(status="inactive", version=MedicationPlan.version + 1)
        )
        total["six_plans_deactivated"] = r.rowcount
    await session.commit()
    print(f"cleanup done: {total}")
    left = (
        (
            await session.execute(
                select(MedicationPlan.plan_id).where(MedicationPlan.medication_label.like("演示%"))
            )
        )
        .scalars()
        .all()
    )
    left_f = (
        (
            await session.execute(
                select(MedicationPlan.plan_id).where(MedicationPlan.plan_id == FROZEN_IDS[0])
            )
        )
        .scalars()
        .all()
        if purge_frozen
        else []
    )
    print(f"verify: 演示计划残留={len(left)} 冻结计划残留={len(left_f)}")


async def activate(session) -> None:
    r = await session.execute(
        update(MedicationPlan)
        .where(MedicationPlan.medication_label.like("演示%"), MedicationPlan.status == "inactive")
        .values(status="active", version=MedicationPlan.version + 1)
    )
    await session.commit()
    print(f"activate done: {r.rowcount} 条演示计划已 active（调度器按 schedule_times 外呼）")


async def main() -> None:
    parser = argparse.ArgumentParser(description="演示用药计划灌库/激活/清理")
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument("--activate", action="store_true")
    parser.add_argument("--include-six", action="store_true")
    parser.add_argument("--purge-frozen", action="store_true")
    args = parser.parse_args()
    engine = create_engine(get_settings())
    factory = create_session_factory(engine)
    async with factory() as session:
        if args.cleanup:
            await cleanup(session, args.include_six, args.purge_frozen)
        elif args.activate:
            await activate(session)
        else:
            await seed(session)
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
