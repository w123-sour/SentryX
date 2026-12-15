"""Build the PostgreSQL Care port with platform-owned authorization."""

from collections.abc import Awaitable, Callable
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import ConfirmIn, HealthIn, OrderIn
from companion.care.confirmation import ReminderConfirmationPort
from companion.care.hospital import HospitalPort
from companion.care.plan_changes import PlanChangeRequestPort
from companion.care.sql_calls import SqlCallRecords
from companion.care.sql_health import SqlHealth
from companion.care.sql_plan_changes import PostgresPlanChangeRepository, PostgresPlanReviewPort
from companion.care.sql_plans import ElderScope, SqlPlans
from companion.care.sql_reminders import PostgresReminderRepository
from companion.care.sql_work_orders import (
    PostgresWorkOrderRepository,
    SqlWorkOrderReads,
    WorkOrderScope,
)
from companion.care.work_orders import (
    WorkOrderClaimPort,
    WorkOrderClosePort,
    WorkOrderCreatePort,
)
from companion.contracts.ports import AuthContext, DomainPort
from companion.domain.models import ReminderCallAttempt
from companion.platform.http import ContractError, unavailable


class PostgresCareWrites:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], datetime],
        resolve_building: Callable[[str], Awaitable[str | None]],
        authorize_thread: Callable[[str, AuthContext], Awaitable[bool]],
        authorize_elder: Callable[[AuthContext, str], Awaitable[bool]],
        authorize_building: Callable[[AuthContext, str], Awaitable[bool]] | None = None,
        work_order_scope: WorkOrderScope | None = None,
        elder_scope: ElderScope | None = None,
        building_of_room: Callable[[str], Awaitable[str | None]] | None = None,
        hospital: HospitalPort | None = None,
        verify_health_source: Callable[[str, int | None, str, str], bool] | None = None,
        verify_turn: Callable[[str, int | None, str, str], bool] | None = None,
        push_staff_call: Callable[[str, dict], Awaitable[bool]] | None = None,
        online_staff: Callable[[], list[str]] | None = None,
        push_elder_call: Callable[[str, dict], Awaitable[bool]] | None = None,
        close_call_room: Callable[[str], Awaitable[object]] | None = None,
    ) -> None:
        self.verify_turn = verify_turn
        self.reminders = PostgresReminderRepository(sessions)
        self._ports: dict[str, DomainPort] = {
            "confirm_reminder": ReminderConfirmationPort(
                self.reminders,
                clock,
                resolve_building,
                authorize_thread,
            ),
            "request_plan_change": PlanChangeRequestPort(
                PostgresPlanChangeRepository(sessions),
                authorize_elder,
                clock,
            ),
            "review_plan_change": PostgresPlanReviewPort(sessions, authorize_elder, clock),
        }

        work_orders = PostgresWorkOrderRepository(sessions)
        if work_order_scope is not None:
            reads = SqlWorkOrderReads(work_orders, work_order_scope)
            self._ports.update(list_work_orders=reads, get_work_order=reads)
        if authorize_building is not None:
            self._ports["claim_work_order"] = WorkOrderClaimPort(
                work_orders,
                authorize_building,
            )
            self._ports["close_work_order"] = WorkOrderClosePort(
                work_orders,
                authorize_building,
                clock,
            )
        if building_of_room is not None:
            self._ports["create_work_order"] = WorkOrderCreatePort(
                work_orders,
                building_of_room,
                clock,
            )

        if elder_scope is not None:
            plans = SqlPlans(sessions, elder_scope)
            self._ports.update(
                list_plans=plans,
                create_plan=plans,
                update_plan=plans,
                list_plan_changes=plans,
            )
            self._ports["record_health"] = SqlHealth(
                sessions,
                elder_scope,
                authorize_thread,
                clock,
                building_of_room=building_of_room,
                hospital=hospital,
                verify_health_source=verify_health_source,
            )
            health = self._ports["record_health"]
            self._ports.update(
                start_health_session=health,
                list_pending_health_reviews=health,
                list_health_records=health,
                review_health=health,
            )
            # 真人通话（紧急帮助）：与提醒外呼分开落档，push_staff_call 为可选，
            # 未接语音链路时仍可建记录，只是护工收不到通知（起点状态 ringing）。
            calls = SqlCallRecords(
                sessions,
                clock=clock,
                resolve_building=resolve_building,
                push_staff=push_staff_call,
                online_staff=online_staff,
                push_elder=push_elder_call,
                close_room=close_call_room,
            )
            self._ports.update(
                start_human_call=calls,
                finish_human_call=calls,
                list_human_calls=calls,
            )

    async def execute(
        self,
        operation: str,
        actor: AuthContext,
        arguments: dict[str, object],
    ) -> object:
        port = self._ports.get(operation)
        if port is None:
            raise unavailable()
        body = arguments.get("body")
        if (
            isinstance(body, OrderIn)
            and body.source_event_id.startswith("sess_")
            and (
                not actor.device_id
                or not self.verify_turn
                or not self.verify_turn(
                    actor.device_id, actor.binding_version, body.source_event_id, body.detail
                )
            )
        ):
            raise ContractError(403, "FORBIDDEN", "无法核验语音事件。")
        if isinstance(body, ConfirmIn) and body.thread_id.startswith("health-"):
            raise ContractError(403, "FORBIDDEN", "健康采集会话不能确认用药。")
        if isinstance(body, (ConfirmIn, HealthIn)) and body.thread_id.startswith("med-"):
            # A device can have multiple simultaneous reminders. Never use one
            # call's thread for a different reminder or a health questionnaire.
            if isinstance(body, HealthIn):
                raise ContractError(403, "FORBIDDEN", "用药来电会话不能提交健康记录。")
            async with self.reminders.sessions() as session:
                match = await session.scalar(
                    select(ReminderCallAttempt.call_id).where(
                        ReminderCallAttempt.call_id == body.thread_id.removeprefix("med-"),
                        ReminderCallAttempt.reminder_id == body.reminder_id,
                    )
                )
            if match is None:
                raise ContractError(403, "FORBIDDEN", "来电与提醒不匹配。")
        return await port.execute(operation, actor, arguments)
