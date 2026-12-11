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
    return elder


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
