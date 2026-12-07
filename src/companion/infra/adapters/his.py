"""HIS / 护工工单 mock：生成递增工单号并留在内存里便于断言。"""

from __future__ import annotations

import logging
from typing import Any

from companion.infra.adapters.base import HisAdapter

logger = logging.getLogger(__name__)


class MockHisAdapter(HisAdapter):
    def __init__(self) -> None:
        self.orders: list[dict[str, Any]] = []
        self._seq = 0

    def create_work_order(self, *, elder_id: str, order_type: str, detail: str) -> str:
        self._seq += 1
        order_id = f"MOCK-WO-{self._seq:04d}"
        logger.info("MOCK 工单 %s elder_id=%s type=%s", order_id, elder_id, order_type)
        self.orders.append(
            {
                "order_id": order_id,
                "elder_id": elder_id,
                "type": order_type,
                "detail": detail,
            }
        )
        return order_id
