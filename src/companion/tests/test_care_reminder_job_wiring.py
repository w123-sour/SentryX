"""提醒调度的生产装配：工厂产物对不对、没装任务时 lifespan 会不会偷偷起。

真库上的轮询行为由 test_care_day05_postgres 覆盖（注入 job_factory 那条），
这里只钉装配本身：仓储/outbox 同一个实例、publisher 随语音开关切换、周期取自配置。
"""

import asyncio
from datetime import timedelta
from typing import Any

import pytest

from companion import main as main_module
from companion.care.reminders import CALL_INTERVAL
from companion.care.signaling_publisher import OfflineCallPublisher, SignalingCallPublisher
from companion.care.sql_reminders import PostgresReminderRepository
from companion.config import get_settings
from companion.main import _build_care_reminder_job, create_app


def _dummy_sessions() -> Any:
    # ★ 工厂只把 session 工厂存进 data class，不建连；这里给个占位对象就够
    return object()


async def test_job_shares_one_postgres_repository_as_outbox() -> None:
    """仓储与 outbox 必须是同一个实例：outbox 的 pending 行靠同一事务写，拆开会丢原子性。"""
    job = _build_care_reminder_job(_dummy_sessions())

    assert isinstance(job.repository, PostgresReminderRepository)
    assert job.outbox is job.repository
    assert job.clock is main_module._now_utc


async def test_job_periods_come_from_settings() -> None:
    """轮询间隔要能配；外呼有效期固定 5 分钟，与 PRD 三次重试窗口对齐。"""
    job = _build_care_reminder_job(_dummy_sessions())

    assert job.poll_interval == timedelta(seconds=get_settings().care_reminder_poll_seconds)
    assert job.call_validity == CALL_INTERVAL


async def test_publisher_follows_speech_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """语音关着用必抛桩（提醒失败要转单），语音开着才走真推送。"""

    class _Speech:
        async def push_event(self, device_id: str, event: dict[str, Any]) -> bool:
            return True

    monkeypatch.setattr(main_module, "_speech", None)
    assert isinstance(_build_care_reminder_job(_dummy_sessions()).publisher, OfflineCallPublisher)

    monkeypatch.setattr(main_module, "_speech", _Speech())
    assert isinstance(_build_care_reminder_job(_dummy_sessions()).publisher, SignalingCallPublisher)


async def test_lifespan_does_not_start_reminders_without_job() -> None:
    """没装任务就不该有 care-reminders 在后台空转。"""
    app = create_app()
    async with app.router.lifespan_context(app):
        assert not any(task.get_name() == "care-reminders" for task in asyncio.all_tasks())
