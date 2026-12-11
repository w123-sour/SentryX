"""Day06 绿3 红测：SqlPreferenceRepo 正式仓储（preferences 表，0006 迁移 schema）。

真库口径同 test_migration_contract：TEST_DATABASE_URL 未配置则跳过（库需已迁移）。
业务语义与内存版同契约（五键封闭/同源幂等/更正替代/跨人隔离），另守两条 DB 红线：
`uq_preferences_active` 部分索引（同键双 active 必须被库拒绝）、`superseded_by` 延迟外键
（"先改旧→插新"的前向引用在提交时校验，2026-12-08 迁移回签红线）。
"""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import insert, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from companion.config import get_settings
from companion.domain.models import Elder, Preference
from companion.infra.db import create_engine, create_session_factory
from companion.services.repos import SqlPreferenceRepo


async def _ensure_elder(engine: AsyncEngine) -> str:
    """偏好属于已登记长者（fk_preferences_elder_id 红线）：先建长者再写偏好。"""
    elder = f"elder_{uuid4().hex[:12]}"
    async with create_session_factory(engine)() as session, session.begin():
        session.add(
            Elder(elder_id=elder, display_name="测试长者", name=None, status="active", version=1)
        )
    _created_elders.append(elder)
    return elder


_created_elders: list[str] = []


@pytest_asyncio.fixture(autouse=True)
async def _clean_shared_db(engine: AsyncEngine) -> AsyncGenerator[None, None]:
    """共享真库进出干净：用完删自己的子表行再删长者（RESTRICT 外键按依赖序）。

    教训（2026-12-11）：测试残留的 preferences/daily_reports 行会以 RESTRICT 外键
    拴住别的域 fixture 的全表 `DELETE FROM elders`，全量真库跑直接炸一片。
    """
    from sqlalchemy import delete

    from companion.domain.models import DailyReport as DailyReportRow

    yield
    ids = list(_created_elders)
    _created_elders.clear()
    if not ids:
        return
    async with create_session_factory(engine)() as session, session.begin():
        await session.execute(delete(Preference).where(Preference.elder_id.in_(ids)))
        await session.execute(delete(DailyReportRow).where(DailyReportRow.elder_id.in_(ids)))
        await session.execute(delete(Elder).where(Elder.elder_id.in_(ids)))


@pytest_asyncio.fixture
async def engine() -> AsyncGenerator[AsyncEngine, None]:
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("TEST_DATABASE_URL 未配置，跳过真库校验")
    engine = create_engine(get_settings())
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def repo(engine: AsyncEngine) -> AsyncGenerator[SqlPreferenceRepo, None]:
    yield SqlPreferenceRepo(factory=create_session_factory(engine))


async def test_sql_remember_and_recall(repo: SqlPreferenceRepo, engine: AsyncEngine) -> None:
    """写入 → list_active 召回同值，键封闭五个。"""
    elder = await _ensure_elder(engine)
    written = await repo.remember(elder, "preferred_name", "王阿姨", f"evt_{uuid4().hex[:8]}")
    assert set(written) == {"elder_id", "key", "value", "status", "source_event_id"}
    assert written["status"] == "active"
    recalled = await repo.list_active(elder)
    assert recalled == [written]


async def test_sql_same_source_retry_idempotent(
    repo: SqlPreferenceRepo, engine: AsyncEngine
) -> None:
    """同 source_event_id 重试：返回原记录（同 preference_id），表内不重复插入。"""
    elder = await _ensure_elder(engine)
    source = f"evt_{uuid4().hex[:8]}"
    first = await repo.remember(elder, "preferred_name", "王阿姨", source)
    retry = await repo.remember(elder, "preferred_name", "王阿姨", source)
    assert retry == first
    assert len(await repo.list_active(elder)) == 1


async def test_sql_correction_supersedes_old_value(
    repo: SqlPreferenceRepo, engine: AsyncEngine
) -> None:
    """更正：同事务"先改旧→插新"，旧 superseded 且 superseded_by 指新、新 active。

    该路径成功本身即证明延迟外键放行了前向引用（新行后插、旧行先指向它），
    提交时由 DB 校验 superseded_by 引用合法性。
    """
    elder = await _ensure_elder(engine)
    await repo.remember(elder, "favorite_genre", "越剧", f"evt_{uuid4().hex[:8]}")
    second = await repo.remember(elder, "favorite_genre", "黄梅戏", f"evt_{uuid4().hex[:8]}")
    assert second["value"] == "黄梅戏" and second["status"] == "active"
    assert await repo.list_active(elder) == [second]
    records = await repo.records()
    mine = [r for r in records if r.elder_id == elder]
    old = next(r for r in mine if r.value == "越剧")
    new = next(r for r in mine if r.value == "黄梅戏")
    assert old.status == "superseded" and old.superseded_by == new.preference_id
    assert new.status == "active" and new.superseded_by is None


async def test_sql_cross_elder_isolated(repo: SqlPreferenceRepo, engine: AsyncEngine) -> None:
    """另一位长者的偏好互不串号。"""
    elder_a = await _ensure_elder(engine)
    elder_b = await _ensure_elder(engine)
    await repo.remember(elder_a, "preferred_name", "王阿姨", f"evt_{uuid4().hex[:8]}")
    assert await repo.list_active(elder_b) == []


async def test_sql_partial_unique_blocks_double_active(engine: AsyncEngine) -> None:
    """DB 红线：uq_preferences_active 部分索引真执行——绕过仓储插两条同键 active 必须被拒。"""
    elder = await _ensure_elder(engine)
    factory: async_sessionmaker[AsyncSession] = create_session_factory(engine)
    async with factory() as session:
        session.add(
            Preference(
                preference_id=f"pref_{uuid4().hex}",
                elder_id=elder,
                key="favorite_genre",
                value="越剧",
                status="active",
                source_event_id=f"evt_{uuid4().hex[:8]}",
            )
        )
        await session.commit()
    with pytest.raises(IntegrityError):
        async with factory() as session:
            await session.execute(
                insert(Preference).values(
                    preference_id=f"pref_{uuid4().hex}",
                    elder_id=elder,
                    key="favorite_genre",
                    value="黄梅戏",
                    status="active",
                    source_event_id=f"evt_{uuid4().hex[:8]}",
                )
            )
            await session.commit()
    # 顺带确认表与部分索引存在（迁移 schema 就位）
    async with engine.connect() as conn:
        names = (
            (
                await conn.execute(
                    text("select indexname from pg_indexes where tablename = 'preferences'")
                )
            )
            .scalars()
            .all()
        )
    assert any("uq_preferences_active" in name for name in names)


# ---------------------------------------------------------------------------
# Day06 绿3 续（2026-12-11，0012 指纹列已落地）：SqlDailyReportRepo
# daily_reports 表（0006 schema + 0012 facts_fingerprint），接口与内存版同契约。
# FK 红线：daily_reports 同样要求先有 elders 行（真库才能暴露的前提）。
# ---------------------------------------------------------------------------

from datetime import UTC, date, datetime  # noqa: E402
from typing import TYPE_CHECKING  # noqa: E402

if TYPE_CHECKING:
    from companion.services.api import DailyReport
    from companion.services.repos import SqlDailyReportRepo


@pytest_asyncio.fixture
async def report_repo(
    engine: AsyncEngine,
) -> AsyncGenerator[SqlDailyReportRepo, None]:
    from companion.services.repos import SqlDailyReportRepo

    yield SqlDailyReportRepo(factory=create_session_factory(engine))


def _ready_report(elder: str, day: date) -> DailyReport:
    from companion.services.api import DailyReport

    return DailyReport(
        elder_id=elder,
        business_date=day,
        status="ready",
        summary="今日有 3 条生活记录。",
        updated_at=datetime.now(UTC),
        audio_url=f"/report-audio/{elder}?business_date={day.isoformat()}&token=t",
        report_version=1,
    )


async def test_sql_report_roundtrip_and_upsert(
    report_repo: SqlDailyReportRepo, engine: AsyncEngine
) -> None:
    """save→get/fingerprint_of 往返全等；同键再存 upsert 收敛同一条不撞唯一约束。"""
    elder = await _ensure_elder(engine)
    day = date(2026, 12, 7)
    ready = _ready_report(elder, day)
    assert await report_repo.save(ready, fingerprint="f" * 64) == ready
    assert await report_repo.get(elder, day) == ready
    assert await report_repo.fingerprint_of(elder, day) == "f" * 64
    # 同 (elder, date) 再存：upsert 覆盖（升版场景），不违反 uq_daily_reports_elder_date
    bumped = ready.model_copy(update={"report_version": 2})
    await report_repo.save(bumped, fingerprint="e" * 64)
    assert await report_repo.get(elder, day) == bumped
    assert await report_repo.fingerprint_of(elder, day) == "e" * 64


async def test_sql_report_empty_three_none(
    report_repo: SqlDailyReportRepo, engine: AsyncEngine
) -> None:
    """空日 empty 入出库三无一致（DB CHECK ck_daily_reports_content 同构）。"""
    from companion.services.api import DailyReport

    elder = await _ensure_elder(engine)
    empty = DailyReport(elder_id=elder, business_date=date(2026, 12, 1), status="empty")
    await report_repo.save(empty, fingerprint="a" * 64)
    got = await report_repo.get(elder, date(2026, 12, 1))
    assert got == empty
    assert (got.summary, got.audio_url, got.report_version) == (None, None, None)


async def test_sql_report_unique_elder_date_enforced(engine: AsyncEngine) -> None:
    """DB 红线：uq_daily_reports_elder_date 真执行——绕过仓储同键插两行必须被拒。"""
    from companion.domain.models import DailyReport as DailyReportRow

    elder = await _ensure_elder(engine)
    factory = create_session_factory(engine)
    values = {"elder_id": elder, "business_date": date(2026, 12, 7), "status": "empty"}
    async with factory() as session:
        session.add(DailyReportRow(report_id=f"report_{uuid4().hex}", **values))
        await session.commit()
    with pytest.raises(IntegrityError):
        async with factory() as session:
            await session.execute(
                insert(DailyReportRow).values(report_id=f"report_{uuid4().hex}", **values)
            )
            await session.commit()


async def test_sql_service_replay_same_fingerprint_keeps_version(
    report_repo: SqlDailyReportRepo, engine: AsyncEngine
) -> None:
    """同事实重放不升版不重合成；事实变化 → 版本+1（Day06 指纹收敛在真库上生效）。"""
    from companion.services.report import ReportService
    from companion.tests.test_services_report import (
        DAILY_FACTS,
        DATE_WITH_FACTS,
        FakeCareGateway,
        RecordingTts,
    )

    elder = await _ensure_elder(engine)
    tts = RecordingTts()
    service = ReportService(repo=report_repo, care=FakeCareGateway(DAILY_FACTS), tts=tts)
    first = await service.get_report(elder, DATE_WITH_FACTS, 1, actor_id="family_demo_a")
    replay = await service.get_report(elder, DATE_WITH_FACTS, 1, actor_id="family_demo_a")
    assert first.report_version == 1
    assert replay == first
    assert len(tts.texts) == 1  # 不重合成（重放指纹相同）
    # 事实变化 → 指纹变 → 版本+1
    changed = {DATE_WITH_FACTS: [DAILY_FACTS[DATE_WITH_FACTS][0]]}
    service2 = ReportService(repo=report_repo, care=FakeCareGateway(changed), tts=tts)
    bumped = await service2.get_report(elder, DATE_WITH_FACTS, 1, actor_id="family_demo_a")
    assert bumped.report_version == 2


async def test_sql_service_audio_restored_after_restart(
    report_repo: SqlDailyReportRepo, engine: AsyncEngine
) -> None:
    """进程重启（_audio 清空、日报在库）：同指纹不升版，但缺音频补合成——
    「补音频不升版」冻结口径；送入 TTS 的仍是脱敏摘要。"""
    from companion.services.report import ReportService
    from companion.tests.test_services_report import (
        DAILY_FACTS,
        DATE_WITH_FACTS,
        FakeCareGateway,
        RecordingTts,
    )

    elder = await _ensure_elder(engine)
    day = DATE_WITH_FACTS
    service1 = ReportService(
        repo=report_repo, care=FakeCareGateway(DAILY_FACTS), tts=RecordingTts()
    )
    first = await service1.get_report(elder, day, 1, actor_id="family_demo_a")
    assert service1.audio_bytes(elder, day) is not None
    # 模拟重启：同一库、全新 service 实例（_audio 为空）
    tts2 = RecordingTts()
    service2 = ReportService(repo=report_repo, care=FakeCareGateway(DAILY_FACTS), tts=tts2)
    restored = await service2.get_report(elder, day, 1, actor_id="family_demo_a")
    assert restored.report_version == first.report_version  # 补音频不升版
    assert tts2.texts == [restored.summary]  # 补合成发生，文本==脱敏摘要
    assert service2.audio_bytes(elder, day) is not None
