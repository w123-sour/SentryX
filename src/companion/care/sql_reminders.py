"""PostgreSQL reminder scheduling, confirmations, and delivery receipts."""

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import date

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import func, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import ConfirmIn, Order, Plan
from companion.care.call_delivery import DeliveryReceipt
from companion.care.confirmation import ConfirmationReceipt
from companion.care.reminders import CallDue, ReminderInstance
from companion.care.sql_receipts import ReceiptScope
from companion.care.sql_work_orders import order_from_row
from companion.contracts.events import CallRequested, CallStatus
from companion.domain import models


def plan_from_row(row: models.MedicationPlan) -> Plan:
    return Plan.model_validate(
        {
            "plan_id": row.plan_id,
            "elder_id": row.elder_id,
            "medication_label": row.medication_label,
            "schedule_times": row.schedule_times,
            "starts_on": row.starts_on,
            "ends_on": row.ends_on,
            "status": row.status,
            "version": row.version,
        }
    )


class PostgresReminderRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self.sessions = sessions

    async def list_plans_for_date(self, business_date: date) -> Sequence[Plan]:
        plan = models.MedicationPlan
        async with self.sessions() as session:
            rows = await session.scalars(
                select(plan)
                .where(
                    plan.status == "active",
                    plan.starts_on <= business_date,
                    or_(plan.ends_on.is_(None), plan.ends_on >= business_date),
                )
                .order_by(plan.plan_id)
            )
            plans = []
            for row in rows:
                try:
                    plans.append(plan_from_row(row))
                except ValidationError:
                    # Legacy rows may have no valid schedule. Never infer a medication time.
                    continue
            return plans

    async def list_waiting_reminders(self) -> Sequence[ReminderInstance]:
        reminder = models.ReminderInstance
        async with self.sessions() as session:
            rows = await session.scalars(
                select(reminder)
                .where(
                    reminder.state == "waiting",
                )
                .order_by(reminder.scheduled_at, reminder.reminder_id)
            )
            return [ReminderInstance.model_validate(row, from_attributes=True) for row in rows]

    async def get_or_create(self, candidate: ReminderInstance) -> ReminderInstance:
        reminder = models.ReminderInstance
        async with self.sessions.begin() as session:
            values = candidate.model_dump(exclude={"plan_snapshot"})
            values["plan_snapshot"] = candidate.model_dump(mode="json")["plan_snapshot"]
            await session.execute(
                insert(reminder)
                .values(**values)
                .on_conflict_do_nothing(
                    constraint="uq_reminder_plan_schedule",
                )
            )
            row = (
                await session.scalars(
                    select(reminder).where(
                        reminder.plan_id == candidate.plan_id,
                        reminder.scheduled_at == candidate.scheduled_at,
                    )
                )
            ).one()
            return ReminderInstance.model_validate(row, from_attributes=True)

    @asynccontextmanager
    async def lock_reminder(self, reminder_id: str) -> AsyncIterator["ReminderTransaction"]:
        async with self.sessions.begin() as session:
            row = await session.get(models.ReminderInstance, reminder_id, with_for_update=True)
            yield ReminderTransaction(session, reminder_id, row)

    async def reserve_pending(
        self,
        due: CallDue,
        create_event: Callable[[], CallRequested | None],
    ) -> CallRequested | None:
        async with self.sessions.begin() as session:
            reminder = await session.get(
                models.ReminderInstance,
                due.reference_id,
                with_for_update=True,
            )
            if reminder is None or reminder.state != "waiting":
                return None
            attempt = await session.get(
                models.ReminderCallAttempt,
                (due.reference_id, due.attempt_no),
            )
            if attempt is not None:
                outbox = await session.scalar(
                    select(models.CareCallOutbox).where(
                        models.CareCallOutbox.call_id == attempt.call_id,
                        models.CareCallOutbox.published_at.is_(None),
                    )
                )
                return CallRequested.model_validate(outbox.event_body) if outbox else None
            event = create_event()
            if event is None:
                return None
            session.add(
                models.ReminderCallAttempt(
                    reminder_id=due.reference_id,
                    attempt_no=due.attempt_no,
                    call_id=event.payload.call_id,
                    due_at=due.due_at,
                    expires_at=event.payload.expires_at,
                )
            )
            await session.flush()
            # The first scheduled call can precede any dialogue. Only the scheduler
            # issues this thread, in the same transaction as the bound device's call.
            binding = models.DeviceBinding
            await session.execute(
                insert(models.ConversationThread).from_select(
                    ["thread_id", "elder_id", "device_id", "identity_source"],
                    select(
                        literal("med-" + event.payload.call_id),
                        binding.elder_id,
                        binding.device_id,
                        literal("device_binding"),
                    ).where(
                        binding.device_id == event.payload.device_id,
                        binding.elder_id == reminder.elder_id,
                    ),
                )
            )
            session.add(
                models.CareCallOutbox(
                    event_id=event.event_id,
                    call_id=event.payload.call_id,
                    event_body=event.model_dump(mode="json"),
                )
            )
            return event

    async def mark_published(self, event_id: str) -> None:
        outbox = models.CareCallOutbox
        async with self.sessions.begin() as session:
            await session.execute(
                update(outbox)
                .where(
                    outbox.event_id == event_id,
                    outbox.published_at.is_(None),
                )
                .values(published_at=func.now())
            )

    @asynccontextmanager
    async def lock_attempt(self, call_id: str) -> AsyncIterator["AttemptTransaction | None"]:
        attempt = models.ReminderCallAttempt
        async with self.sessions.begin() as session:
            row = await session.scalar(
                select(attempt)
                .where(
                    attempt.call_id == call_id,
                )
                .with_for_update()
            )
            yield AttemptTransaction(row) if row is not None else None


class ReminderTransaction:
    def __init__(
        self,
        session: AsyncSession,
        reminder_id: str,
        row: models.ReminderInstance | None,
    ) -> None:
        self.session = session
        self.reminder_id = reminder_id
        self.row = row

    async def get_reminder(self) -> ReminderInstance | None:
        if self.row is None:
            return None
        return ReminderInstance.model_validate(self.row, from_attributes=True)

    async def save_reminder(self, reminder: ReminderInstance) -> None:
        assert self.row is not None and reminder.reminder_id == self.reminder_id
        self.row.state = reminder.state
        self.row.last_outcome = reminder.last_outcome
        self.row.updated_at = reminder.updated_at

    async def find_order(self) -> Order | None:
        row = await self.session.scalar(
            select(models.WorkOrder).where(
                models.WorkOrder.source_event_id == self.reminder_id,
            )
        )
        return order_from_row(row) if row is not None else None

    async def get_or_create_order(self, candidate: Order) -> Order:
        values = candidate.model_dump(exclude={"kind"})
        order = models.WorkOrder
        await self.session.execute(
            insert(order)
            .values(**values, type=candidate.kind)
            .on_conflict_do_nothing(
                index_elements=[order.source_event_id],
                index_where=order.source_event_id.is_not(None),
            )
        )
        saved = await self.find_order()
        assert saved is not None
        return saved

    async def get_confirmation_receipt(self, actor_id: str, key: str) -> ConfirmationReceipt | None:
        scope = ReceiptScope("confirm_reminder", self.reminder_id, actor_id, key)
        receipt = await scope.get(self.session)
        if receipt is None:
            return None
        return ConfirmationReceipt(
            ConfirmIn.model_validate(receipt.response["request"]),
            ReminderInstance.model_validate(receipt.response["result"]),
        )

    async def save_confirmation_receipt(
        self,
        actor_id: str,
        key: str,
        receipt: ConfirmationReceipt,
    ) -> None:
        ReceiptScope("confirm_reminder", self.reminder_id, actor_id, key).save(
            self.session,
            receipt.request,
            receipt.response,
        )


class AttemptTransaction:
    def __init__(self, row: models.ReminderCallAttempt) -> None:
        self.row = row

    async def get_delivery(self) -> DeliveryReceipt | None:
        row = self.row
        if row.delivery_event_id is None:
            return None
        assert row.delivery_occurred_at is not None
        return DeliveryReceipt(
            row.delivery_event_id,
            TypeAdapter(CallStatus).validate_python(row.delivery_status),
            row.delivery_occurred_at,
            row.delivery_reason,
        )

    async def save_delivery(self, receipt: DeliveryReceipt) -> None:
        self.row.delivery_event_id = receipt.event_id
        self.row.delivery_status = receipt.status
        self.row.delivery_occurred_at = receipt.occurred_at
        self.row.delivery_reason = receipt.reason
