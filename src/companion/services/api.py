"""Media and family service contract; no static link grants access to private content."""

from typing import Literal

from fastapi import APIRouter
from pydantic import Field, model_validator

from companion.contracts.models import (
    BusinessDate,
    Contract,
    Id,
    Instant,
    Label,
    Page,
    Text,
    Version,
)
from companion.platform.api import Listing
from companion.platform.http import expose

MediaType = Literal["opera", "movie"]
MediaStatus = Literal["draft", "published", "disabled"]


class MediaIn(Contract):
    media_type: MediaType
    title: Label
    genre: Label | None = None
    era: Label | None = None
    duration_seconds: int = Field(strict=True, gt=0)
    license_ref: Label
    status: MediaStatus = "draft"


class MediaCreate(MediaIn):
    asset_ref: Label


class Media(MediaIn):
    media_id: Id
    version: Version


class MediaPatch(Contract):
    expected_version: Version
    media_type: MediaType | None = None
    title: Label | None = None
    genre: Label | None = None
    era: Label | None = None
    duration_seconds: int | None = Field(default=None, strict=True, gt=0)
    license_ref: Label | None = None
    asset_ref: Label | None = None
    status: MediaStatus | None = None

    @model_validator(mode="after")
    def check_changes(self) -> "MediaPatch":
        values = self.model_dump(exclude_unset=True, exclude={"expected_version"})
        if not values or any(
            value is None and key not in {"genre", "era"} for key, value in values.items()
        ):
            raise ValueError("provide a change; only genre and era can be cleared")
        return self


class MediaList(Listing):
    media_type: MediaType | None = None
    genre: Label | None = None
    era: Label | None = None
    q: Label | None = None


class OutputFormat(Contract):
    format: Literal["json", "audio"] = "json"


class PlaybackGrant(Contract):
    media_id: Id
    playback_session_id: Id
    playback_url: str
    expires_at: Instant
    content_type: str


class MediaProgress(Contract):
    playback_session_id: Id
    position_seconds: float = Field(ge=0, allow_inf_nan=False)
    sequence: int = Field(strict=True, ge=0)


class ReportFilters(OutputFormat):
    elder_id: Id
    business_date: BusinessDate


class DailyReport(Contract):
    elder_id: Id
    business_date: BusinessDate
    status: Literal["ready", "empty"]
    summary: Text | None = None
    updated_at: Instant | None = None
    audio_url: str | None = None
    report_version: Version | None = None

    @model_validator(mode="after")
    def check_status(self) -> "DailyReport":
        if self.status == "empty" and any(
            value is not None for value in (self.summary, self.audio_url, self.report_version)
        ):
            raise ValueError("an empty report cannot contain content or a version")
        if self.status == "ready" and (self.summary is None or self.report_version is None):
            raise ValueError("a ready report requires an active content version")
        return self


class Preference(Contract):
    """低敏偏好对外五键封闭；preference_id/superseded_by 等内部键绝不外露。"""

    elder_id: Id
    key: Id
    value: Text
    status: Literal["active", "superseded"]
    source_event_id: Id


class PreferenceWrite(Contract):
    """写入偏好：elder_id 不由客户端传入，服务端从绑定上下文取。"""

    key: Id
    value: Text
    source_event_id: Id


class Memory(Contract):
    """长期记忆对外五键封闭；embedding 为存储内政绝不外露。"""

    chunk_id: Id
    elder_id: Id
    content: Text
    category: Label | None = None
    created_at: Instant


class MemoryWrite(Contract):
    """写入记忆：elder_id 不由客户端传入，服务端从绑定上下文取。
    embedding 可省略——由服务端经 EmbeddingAdapter 自动生成（Day07 接入）。"""

    content: Text
    category: Label | None = None
    embedding: list[float] | None = None


class MemorySearch(Contract):
    """检索记忆：query 文本由服务端经 EmbeddingAdapter 转向量，或直接传 embedding——
    二选一，都给/都不给拒绝（422）。"""

    query: Text | None = None
    embedding: list[float] | None = None
    limit: int = Field(default=5, strict=True, gt=0)
    category: Label | None = None

    @model_validator(mode="after")
    def check_query_or_embedding(self) -> "MemorySearch":
        if (self.query is None) == (self.embedding is None):
            raise ValueError("query 与 embedding 必须且只能提供一个")
        return self


router = APIRouter(prefix="/api/v1", tags=["services"])
MEDIA = ("device", "staff", "operator")
OP = ("operator",)
expose(
    router,
    "services",
    "GET",
    "/media/search",
    "search_media",
    Page[Media],
    filters=MediaList,
    roles=MEDIA,
)
expose(
    router,
    "services",
    "GET",
    "/media/{media_id}/playback",
    "get_playback",
    PlaybackGrant,
    filters=OutputFormat,
    roles=MEDIA,
    binary=True,
)
expose(
    router,
    "services",
    "PUT",
    "/media/{media_id}/progress",
    "update_media_progress",
    MediaProgress,
    body=MediaProgress,
    roles=("device",),
)
expose(router, "services", "POST", "/media", "create_media", Media, body=MediaCreate, roles=OP)
expose(
    router,
    "services",
    "PATCH",
    "/media/{media_id}",
    "update_media",
    Media,
    body=MediaPatch,
    roles=OP,
)
expose(
    router,
    "services",
    "GET",
    "/family/reports/daily",
    "get_daily_report",
    DailyReport,
    filters=ReportFilters,
    roles=("family",),
    binary=True,
)
expose(
    router,
    "services",
    "GET",
    "/elders/{elder_id}/preferences",
    "get_preferences",
    Page[Preference],
    filters=Listing,
    roles=("device",),
)
expose(
    router,
    "services",
    "POST",
    "/elders/{elder_id}/preferences",
    "remember_preference",
    Preference,
    body=PreferenceWrite,
    roles=("device",),
)
expose(
    router,
    "services",
    "POST",
    "/elders/{elder_id}/memories",
    "add_memory",
    Memory,
    body=MemoryWrite,
    roles=("device",),
)
expose(
    router,
    "services",
    "POST",
    "/elders/{elder_id}/memories/search",
    "search_memory",
    list[Memory],
    body=MemorySearch,
    roles=("device",),
)
