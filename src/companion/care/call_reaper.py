"""后台收口悬挂的真人通话（响铃超时 → no_answer，接听/通话中掉线 → ended）。

护工端掉线或没点接听时，通话记录会永远停在未终态，长者端一直显示"正在呼叫"。
这个任务周期性调用 SqlCallRecords.expire_stale_calls()，把超窗的行收口成终态，
通知两端 + 销毁 8765 桥接房间；响铃超时还会补一张求助工单，避免长者的 SOS 消失。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import timedelta

from companion.care.sql_calls import SqlCallRecords

LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class CallReaperJob:
    records: SqlCallRecords
    poll_interval: timedelta = timedelta(seconds=30)

    def __post_init__(self) -> None:
        if self.poll_interval <= timedelta(0):
            raise ValueError("poll_interval must be positive")

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        task = asyncio.create_task(self._run(), name="care-call-reaper")
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def _run(self) -> None:
        while True:
            # 先等一个周期再扫：启动瞬间不要去动刚写下的响铃记录。
            await asyncio.sleep(self.poll_interval.total_seconds())
            try:
                expired = await self.records.expire_stale_calls()
            except Exception as error:
                # 收口失败不能拖垮进程：下一轮再试，悬挂行由忙线窗口兜底。
                LOG.error("通话响铃超时收口失败 error_type=%s", type(error).__name__)
                continue
            if expired:
                LOG.info("通话响铃超时收口完成 expired=%s", expired)
