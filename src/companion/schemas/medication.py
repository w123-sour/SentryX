"""用药计划与口头确认。"""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import BaseModel, Field


class MedicationPlanCreate(BaseModel):
    plan_id: str
    drug_name: str
    dose: str
    schedule: dict[str, Any]
    start_date: date | None = None
    end_date: date | None = None


class MedicationPlanResponse(MedicationPlanCreate):
    elder_id: str


class MedicationConfirmRequest(BaseModel):
    """长者口头确认：confirmed=False 或超时未应答将触发 5 分钟后重试。"""

    confirmed: bool
    thread_id: str | None = None
