"""工单恢复的对账查询：只读既有工单，任务持久化等待成员 1 的迁移。

恢复任务表（来源、状态、租约、重试、回执）需要新 revision；本文件先提供
按来源与当前授权范围找回原单的能力，避免“已提交但回执丢失”重复建单。
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.contracts.ports import AuthContext
from companion.domain.models import WorkOrder

ElderScope = Callable[[AuthContext], Select[str | None]]


class SqlWorkOrderLookup:
    """按业务来源与当前授权范围对账；不存在或越权都返回 None。"""

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        scope: ElderScope,
    ) -> None:
        self._sessions = sessions
        self._scope = scope

    async def find(self, source_event_id: str, actor: AuthContext) -> str | None:
        if actor.elder_id is None:
            return None
        query = select(WorkOrder.order_id).where(
            WorkOrder.source_event_id == source_event_id,
            WorkOrder.elder_id == actor.elder_id,
            WorkOrder.elder_id.in_(self._scope(actor)),
        )
        async with self._sessions() as session:
            return await session.scalar(query)
