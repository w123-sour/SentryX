"""Build the PostgreSQL Care port with platform-owned authorization."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.care.api import ConfirmIn, HealthIn, OrderIn
from companion.care.confirmation import ReminderConfirmationPort
from companion.care.hospital import HospitalPort
from companion.care.plan_changes import PlanChangeRequestPort
from companion.care.sources import CareSpeech, verified_source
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

# 语音工单只保留结构化摘要：定稿原文仅用于来源核验，不得进入仓储、看板或审计。
VOICE_ORDER_DETAILS = {
    "help_request": "语音求助：长者请求护工到房间协助",
    "sensitive_event": "语音安全事项：请护工立即到房间查看",
}


def voice_order(body: OrderIn) -> OrderIn | None:
    """Return the sanitized voice order; None means this kind is not open to voice tools."""
    detail = VOICE_ORDER_DETAILS.get(body.kind)
    if detail is None:
        return None
    return body.model_copy(update={"detail": detail})


# 通话兜底工单：长者按了 SOS 却没人接（发起阶段就没接通 / 响铃超时 / 护工拒接 /
# 忙线 / 明确未接听）时必须留下一张单，否则这条求助只会变成一条终态通话记录，
# 没人跟进。幂等键与平板端建单统一成 sos-{call_id}：发起阶段后端先建一张，平板端
# 随后那次建单命中同一来源事件直接返回已有工单，重复收口或回执重放也不会重单。
CALL_FALLBACK_DETAILS = {
    "timeout": "长者发起紧急通话，护工超时未接听，请尽快到房间查看",
    "declined": "长者发起紧急通话，护工暂时无法接听，请尽快到房间查看",
    "busy": "长者发起紧急通话，值班护工正在忙线，请尽快到房间查看",
    "no_answer": "长者发起紧急通话，护工未接听，请尽快到房间查看",
    "no_staff": "长者发起紧急通话，当前无护工在线，请尽快到房间查看",
    "push_failed": "长者发起紧急通话，来电未能送达护工，请尽快到房间查看",
}
# 新增状态忘了配文案时也要把单建出来：求助不能因为一句文案缺失而消失。
CALL_FALLBACK_DEFAULT_DETAIL = "长者发起紧急通话，护工未能接听，请尽快到房间查看"


class CallFallbackOrder(Protocol):
    """通话兜底建单回调。

    device_id / room_id 可省略：发起阶段由调用方带上自己的设备会话（与平板端建单
    同源），后台收口没有发起方才按长者反查现场。用 Protocol 而不是裸 Callable，
    否则"后两个参数可选"这件事在类型上表达不出来，调用方少传一个就被判参数不足。
    """

    async def __call__(
        self,
        call_id: str,
        elder_id: str,
        building_id: str,
        reason: str,
        device_id: str | None = ...,
        room_id: str | None = ...,
    ) -> object: ...


def call_fallback_order(
    repository: PostgresWorkOrderRepository,
    device_room_of_elder: Callable[[str], Awaitable[tuple[str, str] | None]] | None,
    clock: Callable[[], datetime],
) -> CallFallbackOrder | None:
    """Build the callable that files a help order for a call nobody answered."""
    if device_room_of_elder is None:
        return None

    async def create(
        call_id: str,
        elder_id: str,
        building_id: str,
        reason: str,
        device_id: str | None = None,
        room_id: str | None = None,
    ) -> object:
        # 发起阶段由调用方带上设备会话自己的设备与房间：与平板端建单同源，
        # 两边合并时不会因为现场不一致被拒。后台收口没有发起方才反查。
        if not device_id or not room_id:
            located = await device_room_of_elder(elder_id)
            if located is None:
                raise ContractError(
                    404, "CALL_FALLBACK", "长者没有唯一可派单设备，无法补建求助工单"
                )
            device_id, room_id = located
        return await repository.create_order(
            elder_id,
            building_id,
            OrderIn(
                source_event_id=f"sos-{call_id}",
                kind="help_request",
                detail=CALL_FALLBACK_DETAILS.get(reason, CALL_FALLBACK_DEFAULT_DETAIL),
            ),
            clock(),
            device_id,
            room_id,
        )

    return create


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
        speech: CareSpeech | None = None,
        recovery: DomainPort | None = None,
        push_staff_call: Callable[[str, dict], Awaitable[bool]] | None = None,
        online_staff: Callable[[], list[str]] | None = None,
        push_elder_call: Callable[[str, dict], Awaitable[bool]] | None = None,
        close_call_room: Callable[[str], Awaitable[object]] | None = None,
        device_room_of_elder: Callable[[str], Awaitable[tuple[str, str] | None]] | None = None,
    ) -> None:
        self.speech = speech
        self.reminders = PostgresReminderRepository(sessions)
        # 真人通话仓储：装配后由 lifespan 挂超时收口任务（悬挂通话 → 终态）。
        self.calls: SqlCallRecords | None = None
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

        if recovery is not None:
            self._ports["get_work_order_recovery"] = recovery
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
                speech=speech,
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
                fallback_order=call_fallback_order(work_orders, device_room_of_elder, clock),
            )
            self._ports.update(
                start_human_call=calls,
                finish_human_call=calls,
                list_human_calls=calls,
            )
            self.calls = calls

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
        if isinstance(body, OrderIn) and body.source_event_id.startswith("sess_"):
            sanitized = voice_order(body)
            if sanitized is None:
                raise ContractError(403, "FORBIDDEN", "语音工单仅支持求助与安全事项。")
            # 原文只用于来源核验；通过后立刻换成结构化摘要，避免进入仓储与看板。
            if not verified_source(self.speech, actor, body.source_event_id, body.detail):
                raise ContractError(403, "FORBIDDEN", "无法核验语音事件。")
            arguments = {**arguments, "body": sanitized}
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
