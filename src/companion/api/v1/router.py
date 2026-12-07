"""v1 路由汇总。"""

from __future__ import annotations

from fastapi import APIRouter

from companion.api.v1 import (
    auth,
    dialogues,
    elders,
    health,
    health_records,
    media,
    medications,
    work_orders,
)

router = APIRouter(prefix="/api/v1")
router.include_router(auth.router)
router.include_router(elders.router)
router.include_router(dialogues.router)
router.include_router(medications.router)
router.include_router(health_records.router)
router.include_router(work_orders.router)
router.include_router(media.router)

__all__ = ["health", "router"]
