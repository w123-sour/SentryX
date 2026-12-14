"""Family-safe facts for the authorized internal report reader."""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import DateTime, case, cast, func, literal, select, union_all
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.reminders import BUSINESS_TIMEZONE
from companion.domain.models import (
    CareIdempotencyReceipt,
    HealthRecord,
    ReminderInstance,
    WorkOrder,
)


@dataclass(frozen=True)
class SqlDailyFactsGateway:
    sessions: async_sessionmaker[AsyncSession]

    async def daily_facts(self, elder_id: str, business_date: date) -> list[dict[str, str]]:
        start = datetime.combine(business_date, time.min, BUSINESS_TIMEZONE)
        end = start + timedelta(days=1)

        # A late confirmation keeps state=escalated. Further submissions can move updated_at,
        # so preserve the first confirmed business time, even across Shanghai midnight.
        receipt = CareIdempotencyReceipt
        reminder = ReminderInstance
        first_late = (
            select(
                func.min(
                    cast(receipt.response["result"]["updated_at"].astext, DateTime(timezone=True))
                )
            )
            .where(
                receipt.operation == "confirm_reminder",
                receipt.target_id == reminder.reminder_id,
                receipt.response["request"]["result"].astext == "confirmed",
            )
            .correlate(reminder)
            .scalar_subquery()
        )
        confirmed_at = case(
            (reminder.state == "confirmed", reminder.updated_at),
            (
                reminder.state == "escalated",
                func.coalesce(
                    first_late, case((reminder.last_outcome == "confirmed", reminder.updated_at))
                ),
            ),
        )
        confirmations = select(
            reminder.reminder_id.label("source_id"),
            literal("medication").label("kind"),
            confirmed_at.label("occurred_at"),
            literal("长者自述已服。").label("summary_fragment"),
        ).where(
            reminder.elder_id == elder_id,
            reminder.state.in_(("confirmed", "escalated")),
            reminder.scheduled_at < end,
        )

        # A transfer and a later confirmation are distinct events. Never infer adherence
        # from delivery, and never expose an order's detail or resolution.
        # kind 语义钉（PR#132 评审条件②，成员5 代补）：转人工属"用药事件链"一环，与确认同链
        # 标 medication；真正的"完成跟进"事件走下方 follow_up。勿顺手改枚举（值域已冻结）。
        transfers = select(
            WorkOrder.order_id,
            literal("medication"),
            WorkOrder.created_at,
            literal("用药提醒已转人工跟进。"),
        ).where(WorkOrder.elder_id == elder_id, WorkOrder.type == "missed_dose")
        health = select(
            HealthRecord.record_id,
            literal("health"),
            HealthRecord.recorded_at,
            case(
                (
                    func.jsonb_array_length(HealthRecord.missing_fields) > 0,
                    "已完成健康自报，部分项目缺项。",
                ),
                (
                    HealthRecord.review_state.in_(("pending_staff", "pending_doctor")),
                    "已完成健康自报，待工作人员复核。",
                ),
                else_="已完成健康自报。",
            ),
        ).where(HealthRecord.elder_id == elder_id, HealthRecord.source == "self_report")
        follow_up = select(
            WorkOrder.order_id,
            literal("follow_up"),
            WorkOrder.closed_at,
            literal("护工已完成人工跟进。"),
        ).where(
            WorkOrder.elder_id == elder_id,
            WorkOrder.status == "closed",
            WorkOrder.type.in_(("missed_dose", "health_alert", "help_request")),
        )
        facts = union_all(confirmations, transfers, health, follow_up).subquery()
        query = (
            select(facts)
            .where(facts.c.occurred_at >= start, facts.c.occurred_at < end)
            .order_by(facts.c.occurred_at, facts.c.kind, facts.c.source_id)
        )
        async with self.sessions() as session:
            rows = (await session.execute(query)).mappings()
            return [
                {
                    "source_id": row["source_id"],
                    "kind": row["kind"],
                    "occurred_at": row["occurred_at"]
                    .astimezone(UTC)
                    .isoformat()
                    .replace("+00:00", "Z"),
                    "summary_fragment": row["summary_fragment"],
                }
                for row in rows
            ]
