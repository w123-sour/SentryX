"""Care domain transport. All durable effects are owned by the injected care port."""

from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import Field, StringConstraints, model_validator

from companion.contracts.models import (
    BusinessDate,
    Contract,
    Id,
    Instant,
    Label,
    Page,
    Status,
    Text,
    Version,
)
from companion.platform.api import Listing
from companion.platform.http import expose

Confirmation = Literal["confirmed", "not_taken", "refused", "unclear"]
Grade = Literal["green", "yellow", "red", "undetermined"]
ReviewState = Literal["none", "pending_staff", "pending_doctor", "resolved"]
Kind = Literal["missed_dose", "sensitive_event", "health_alert", "help_request", "identity_verify"]
WorkState = Literal["open", "in_progress", "closed"]
PlanChangeState = Literal["pending", "approved", "rejected"]
TimeOfDay = Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")]


class PlanIn(Contract):
    medication_label: Label
    schedule_times: list[TimeOfDay] = Field(min_length=1)
    starts_on: BusinessDate
    ends_on: BusinessDate | None = None
    status: Status = "active"

    @model_validator(mode="after")
    def check_schedule(self) -> "PlanIn":
        if len(set(self.schedule_times)) != len(self.schedule_times):
            raise ValueError("schedule times must be unique")
        if self.ends_on is not None and self.ends_on < self.starts_on:
            raise ValueError("plan end must not precede its start")
        return self


class PlanChanges(Contract):
    medication_label: Label | None = None
    schedule_times: list[TimeOfDay] | None = Field(default=None, min_length=1)
    starts_on: BusinessDate | None = None
    ends_on: BusinessDate | None = None
    status: Status | None = None

    @model_validator(mode="after")
    def explicit_values(self) -> "PlanChanges":
        values = self.model_dump(exclude_unset=True, exclude={"expected_version"})
        if not values or any(value is None and key != "ends_on" for key, value in values.items()):
            raise ValueError("provide a change; only the end date can be cleared")
        if self.schedule_times is not None and len(set(self.schedule_times)) != len(
            self.schedule_times
        ):
            raise ValueError("schedule times must be unique")
        return self


class PlanPatch(PlanChanges):
    expected_version: Version


class Plan(PlanIn):
    plan_id: Id
    elder_id: Id
    version: Version


class PlanList(Listing):
    status: Status | None = None


class ConfirmIn(Contract):
    reminder_id: Id
    result: Confirmation
    thread_id: Id


class Reminder(Contract):
    reminder_id: Id
    plan_id: Id
    elder_id: Id
    scheduled_at: Instant
    plan_version: Version
    state: Literal["waiting", "confirmed", "escalated"]
    last_outcome: Confirmation | None
    updated_at: Instant


class ChangeIn(Contract):
    elder_id: Id
    plan_id: Id
    base_plan_version: Version
    changes: PlanChanges
    reason: Text


class Change(ChangeIn):
    change_id: Id
    requested_by: Id
    status: PlanChangeState
    requested_at: Instant
    reviewed_by: Id | None = None
    reviewed_at: Instant | None = None
    review_note: Text | None = None


class ChangeList(Listing):
    status: PlanChangeState | None = None
    elder_id: Id | None = None


class ChangeReview(Contract):
    decision: Literal["approve", "reject"]
    note: Text


class HealthSession(Contract):
    thread_id: Id
    elder_id: Id


class _HealthFields(Contract):
    systolic: int | None = Field(default=None, strict=True, gt=0)
    diastolic: int | None = Field(default=None, strict=True, gt=0)
    sleep_hours: float | None = Field(default=None, ge=0, le=24, allow_inf_nan=False)
    mood: Label | None = None
    chief_complaint: Text | None = None
    # ★ 0016 E10-D：来源事件号（turn_id/call_id/reminder_id），手动采集留 NULL
    source_event_id: Id | None = None


class RecoveryStatus(Contract):
    state: Literal["pending", "done", "stopped"]


class HealthIn(_HealthFields):
    thread_id: Id


class HealthRecord(_HealthFields):
    # Historical imports can predate session tracking. New writes still require an Id.
    thread_id: Id | None
    record_id: Id
    elder_id: Id
    recorded_at: Instant
    source: Literal["self_report"] = "self_report"
    missing_fields: list[str]
    grade: Grade
    matched_rules: list[str]
    review_state: ReviewState
    # 关联工单与模拟医院回执：只读派生字段，由服务端按业务事件号回填。
    order_id: Id | None = None
    hospital_receipt: Id | None = None


class DateList(Listing):
    date_from: BusinessDate | None = None
    date_to: BusinessDate | None = None

    @model_validator(mode="after")
    def check_range(self) -> "DateList":
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("invalid date range")
        return self


class HealthList(DateList):
    grade: Grade | None = None


class PendingHealthReview(Contract):
    record_id: Id
    thread_id: Id | None
    elder_id: Id
    grade: Grade
    review_state: ReviewState
    recorded_at: Instant
    order_id: Id | None


class HealthReview(Contract):
    thread_id: Id
    decision: Literal["confirm", "dismiss", "follow_up", "escalate"]
    note: Text


class OrderIn(Contract):
    source_event_id: Id
    kind: Kind
    detail: Text


class Order(OrderIn):
    order_id: Id
    elder_id: Id | None
    # ★ 0015：身份锚点——无主工单 elder_id 为空时，靠设备/房间定位现场。
    #   服务端从会话注入，不采信客户端；字段可空兼容有主工单只填 elder_id。
    device_id: Id | None = None
    room_id: Id | None = None
    building_id: Id
    status: WorkState
    assignee_id: Id | None = None
    closed_at: Instant | None = None
    resolution: Text | None = None
    created_at: Instant
    version: Version


class OrderList(DateList):
    status: WorkState | None = None
    kind: Kind | None = None


class Claim(Contract):
    expected_version: Version


class Close(Claim):
    resolution: Text


router = APIRouter(prefix="/api/v1", tags=["care"])
MD = ("doctor",)
CARE = ("staff", "doctor")
PLANS = "/elders/{elder_id}/medications"
expose(
    router,
    "care",
    "GET",
    PLANS,
    "list_plans",
    Page[Plan],
    filters=PlanList,
    roles=("device", *CARE),
)
expose(router, "care", "POST", PLANS, "create_plan", Plan, body=PlanIn, roles=MD)
expose(router, "care", "PATCH", PLANS + "/{plan_id}", "update_plan", Plan, body=PlanPatch, roles=MD)
expose(
    router,
    "care",
    "POST",
    PLANS + "/{plan_id}/confirm",
    "confirm_reminder",
    Reminder,
    body=ConfirmIn,
    roles=("device",),
    idempotent=True,
)
expose(
    router,
    "care",
    "GET",
    "/medication-plan-changes",
    "list_plan_changes",
    Page[Change],
    filters=ChangeList,
    roles=CARE,
)
expose(
    router,
    "care",
    "POST",
    "/medication-plan-changes",
    "request_plan_change",
    Change,
    body=ChangeIn,
    roles=("staff",),
    idempotent=True,
)
expose(
    router,
    "care",
    "POST",
    "/medication-plan-changes/{change_id}/review",
    "review_plan_change",
    Change,
    body=ChangeReview,
    roles=MD,
    idempotent=True,
)
expose(
    router,
    "care",
    "POST",
    "/health-sessions",
    "start_health_session",
    HealthSession,
    roles=("device",),
)
expose(
    router,
    "care",
    "POST",
    "/health-records",
    "record_health",
    HealthRecord,
    body=HealthIn,
    roles=("device",),
)
expose(
    router,
    "care",
    "GET",
    "/elders/{elder_id}/health-records",
    "list_health_records",
    Page[HealthRecord],
    filters=HealthList,
    roles=MD,
)
expose(
    router,
    "care",
    "GET",
    "/health-records/pending-review",
    "list_pending_health_reviews",
    Page[PendingHealthReview],
    filters=Listing,
    roles=("staff",),
)
expose(
    router,
    "care",
    "POST",
    "/health/hitl/resume",
    "review_health",
    HealthRecord,
    body=HealthReview,
    roles=CARE,
    idempotent=True,
)
expose(
    router,
    "care",
    "GET",
    "/work-orders",
    "list_work_orders",
    Page[Order],
    filters=OrderList,
    roles=CARE,
)
expose(
    router,
    "care",
    "POST",
    "/work-orders",
    "create_work_order",
    Order,
    body=OrderIn,
    roles=("device", *CARE),
    idempotent=True,
)
expose(router, "care", "GET", "/work-orders/{order_id}", "get_work_order", Order, roles=CARE)
expose(
    router,
    "care",
    "GET",
    "/work-order-recoveries/{turn_id}",
    "get_work_order_recovery",
    RecoveryStatus,
    roles=("device",),
)
expose(
    router,
    "care",
    "POST",
    "/work-orders/{order_id}/claim",
    "claim_work_order",
    Order,
    body=Claim,
    roles=("staff",),
    idempotent=True,
)
expose(
    router,
    "care",
    "POST",
    "/work-orders/{order_id}/close",
    "close_work_order",
    Order,
    body=Close,
    roles=("staff",),
    idempotent=True,
)


# ---- 真人通话（长者↔护工，紧急帮助）----
class CallStartIn(Contract):
    elder_id: Id
    staff_id: Id | None = None  # 缺省由后端选在线值班护工


class CallStartOut(Contract):
    call_id: Id
    room_id: Id
    status: str


class CallFinishIn(Contract):
    call_id: Id
    status: Literal["accepted", "declined", "busy", "no_answer", "ended"]
    end_reason: str | None = None
    connected_at: Instant | None = None


class CallFinishOut(Contract):
    call_id: Id
    status: str
    duration_ms: int | None = None


class CallOut(Contract):
    call_id: Id
    room_id: Id
    elder_id: Id
    staff_id: Id
    building_id: str
    status: str
    created_at: Instant | None = None
    connected_at: Instant | None = None
    ended_at: Instant | None = None
    duration_ms: int | None = None


expose(
    router,
    "care",
    "POST",
    "/calls",
    "start_human_call",
    CallStartOut,
    body=CallStartIn,
    roles=("device",),
    idempotent=True,
)
expose(
    router,
    "care",
    "POST",
    "/calls/{call_id}/finish",
    "finish_human_call",
    CallFinishOut,
    body=CallFinishIn,
    roles=("device", "staff"),
    idempotent=True,
)
expose(
    router,
    "care",
    "GET",
    "/calls",
    "list_human_calls",
    Page[CallOut],
    roles=("staff", "doctor", "operator"),
)
