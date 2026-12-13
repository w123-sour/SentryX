"""Versioned signaling and audio events for the care and voice owners."""

from typing import Generic, Literal, TypeVar

from pydantic import Field

from companion.contracts.models import Contract, Id, Instant, Label, Score

T = TypeVar("T")
CallStatus = Literal["delivered", "accepted", "declined", "offline", "expired", "failed"]


class Event(Contract, Generic[T]):
    event_id: Id
    version: Literal[1] = 1
    occurred_at: Instant
    trace_id: Id
    payload: T


class CallRequestedPayload(Contract):
    call_id: Id
    device_id: Id
    purpose: Literal["medication", "health"]
    reference_id: Id
    expires_at: Instant
    # Day06 G1 增量：提醒计划快照（可选，旧事件缺省为 None）。
    # 平板接听后直接展示药品与服用时间，无需反查端点。
    plan_id: Id | None = None
    medication_label: Label | None = None
    schedule_times: list[str] | None = None  # 约定 "HH:MM"，与 PlanSnapshot 一致


class CallRequested(Event[CallRequestedPayload]):
    event_type: Literal["call.requested.v1"] = "call.requested.v1"


class CallResponsePayload(Contract):
    call_id: Id
    status: Literal["accepted", "declined"]


class CallResponse(Event[CallResponsePayload]):
    event_type: Literal["call.response.v1"] = "call.response.v1"


class CallDeliveryPayload(Contract):
    call_id: Id
    status: CallStatus
    reason: str | None = None


class CallDelivery(Event[CallDeliveryPayload]):
    event_type: Literal["call.delivery.v1"] = "call.delivery.v1"


class SpeechTranscriptPayload(Contract):
    turn_id: Id
    kind: Literal["partial", "final"]
    text: str = Field(max_length=1000)
    confidence: Score | None = None


class SpeechTranscript(Event[SpeechTranscriptPayload]):
    event_type: Literal["speech.transcript.v1"] = "speech.transcript.v1"


class SpeechCancelPayload(Contract):
    turn_id: Id
    reason: Literal["interrupted", "stopped", "timeout"]
    # 可选：同时取消的 ASR turn_id（前端打断播报时，ASR 转写可能还有晚到 final）
    # 留空=只取消播报 turn；有值=播报+ASR 两个 turn 一起取消
    asr_turn_id: Id | None = None


class SpeechCancel(Event[SpeechCancelPayload]):
    event_type: Literal["speech.cancel.v1"] = "speech.cancel.v1"


class SpeechPlaybackPayload(Contract):
    """Actual speaker output for one turn; playback start is not first-chunk time."""

    turn_id: Id
    session_id: Id
    audio_ref: str = Field(min_length=1, max_length=512)
    started_at: Instant
    played_ms: int = Field(strict=True, ge=0)
    completed: bool


class SpeechPlayback(Event[SpeechPlaybackPayload]):
    event_type: Literal["speech.playback.v1"] = "speech.playback.v1"
