"""家属 H5 联调演示数据：为 elder_demo_a 灌入 2026-12-07 三条真实生活记录。

与冻结夹具 DAILY_FACTS（test_services_report.py，值与 contracts/fixtures/care.day01.json
逐字段对齐）同构：reminder_demo_01（medication）/ health_demo_01（health）/
follow_up_demo_01（follow_up），经真实 SqlDailyFactsGateway 读出即为同一组三条；
2026-12-01 不灌任何行（empty 三无演示日）。

药名/剂量/血压故意真实（氨氯地平 / 5mg / 165/95），用于核验脱敏摘要零泄漏——
build_summary 只读条数 + summary_fragment，这些原始敏感明细绝不进日报。

运行顺序：docker compose up -d db → uv run --extra dev alembic upgrade head
→ uv run --extra dev python scripts/seed_teaching.py
→ uv run --extra dev python scripts/seed_care_demo.py。
幂等：按主键 merge，重跑不产生重复行；只打印行数，不打印病情明细。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime

from sqlalchemy import func, select

from companion.config import get_settings
from companion.domain.models import HealthRecord, MedicationPlan, ReminderInstance, WorkOrder
from companion.infra.db import create_engine, create_session_factory

ELDER = "elder_demo_a"


def _at(hour_utc: int, minute: int) -> datetime:
    """2026-12-07 的 UTC 时刻（北京时间 = UTC+8，见冻结夹具注释）。"""
    return datetime(2026, 12, 7, hour_utc, minute, tzinfo=UTC)


# 2026-12-07 三条事实的源头行；source_id / occurred_at 与冻结夹具逐字段对齐：
#   reminder_demo_01  medication  00:01Z（北京 08:01）"长者自述已服。"
#   health_demo_01    health      11:00Z（北京 19:00）"已完成健康自报，部分项目缺项。"
#   follow_up_demo_01 follow_up   12:00Z（北京 20:00）"护工已完成人工跟进。"
# 工单用 help_request（closed）：转人工事实只归 missed_dose，避免多出第四条。
ROWS = [
    MedicationPlan(
        plan_id="med_plan_demo_01",
        elder_id=ELDER,
        drug_name="氨氯地平",
        dose="5mg",
        schedule={"daily": True, "times": ["08:00"]},
        medication_label="氨氯地平",
        schedule_times=["08:00"],
        start_date=date(2026, 12, 1),
        starts_on=date(2026, 12, 1),
        status="active",
        version=1,
    ),
    ReminderInstance(
        reminder_id="reminder_demo_01",
        plan_id="med_plan_demo_01",
        elder_id=ELDER,
        scheduled_at=_at(0, 1),
        plan_version=1,
        plan_snapshot={"drug_name": "氨氯地平", "dose": "5mg", "times": ["08:00"]},
        state="confirmed",
        last_outcome="confirmed",
        updated_at=_at(0, 1),
    ),
    HealthRecord(
        record_id="health_demo_01",
        elder_id=ELDER,
        recorded_at=_at(11, 0),
        bp="165/95",
        sleep=6.5,
        mood="一般",
        chief_complaint="偶有头晕，无其他不适。",
        systolic=165,
        diastolic=95,
        sleep_hours=6.5,
        source="self_report",
        grade="yellow",
        review_state="none",
        missing_fields=["blood_pressure"],
        matched_rules=[],
    ),
    WorkOrder(
        order_id="follow_up_demo_01",
        elder_id=ELDER,
        type="help_request",
        status="closed",
        created_at=_at(9, 0),
        closed_at=_at(12, 0),
        detail="长者主诉偶有头晕，护工上门跟进。",
        resolution="已上门确认长者状态平稳。",
        version=1,
    ),
]


async def main() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    async with factory() as session:
        for row in ROWS:
            await session.merge(row)
        await session.commit()
        for model in (MedicationPlan, ReminderInstance, HealthRecord, WorkOrder):
            count = (await session.execute(select(func.count()).select_from(model))).scalar_one()
            print(f"{model.__tablename__}: {count}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
