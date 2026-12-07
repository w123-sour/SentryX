"""健康采集结构化输出（AGENTS.md 3.2 流 5）。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class HealthRecordCreate(BaseModel):
    bp: str | None = Field(default=None, description="血压自报，如 130/85")
    sleep: float | None = Field(default=None, ge=0, le=24, description="睡眠时长（小时）")
    mood: str | None = Field(default=None, description="情绪自评")
    chief_complaint: str | None = Field(default=None, description="主诉")


class HealthRecordResponse(HealthRecordCreate):
    record_id: str
    elder_id: str
    recorded_at: datetime
