"""v1 路由汇总。

DEPRECATED —— 仅测试挂载，勿加进 main.py 的 include_router：
生产路由在 platform/care/dialogue/services 各域的 api.py（均自带 /api/v1 前缀），
本 router 挂进去会与之冲突。详见 companion.api.v1 包说明。
"""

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
