"""工单创建请求。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class WorkOrderCreate(BaseModel):
    elder_id: str = Field(min_length=1)
    order_type: str = Field(min_length=1, max_length=32)
    detail: str = Field(max_length=1000)
