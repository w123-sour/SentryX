"""平台域长老 scope：care 的计划/变更/健康读侧靠它在 SQL 层收窄。

真库专用（返回的是 SQL 表达式，内存形态没有等价物）。重点钉 device 支：
设备没有 access_binding 行，若套 doctor 那支会得空集，平板查看自己的
用药计划就变成空列表。
"""

import os
from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from sqlalchemy import Select, delete
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from companion.contracts.ports import AuthContext
from companion.domain.models import (
    AccessBinding,
    Device,
    DeviceBinding,
    DeviceRegistration,
    Elder,
    Persona,
    PlatformAccount,
    PlatformSession,
    Room,
)
from companion.platform.db_store import SqlPlatformRepository
from companion.platform.seed import seed_sql


@pytest_asyncio.fixture
async def factory() -> AsyncGenerator[async_sessionmaker[AsyncSession], None]:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL 未配置，跳过真库回归")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session, session.begin():
        for model in (
            PlatformSession,
            DeviceBinding,
            AccessBinding,
            DeviceRegistration,
            PlatformAccount,
            Device,
            Room,
            Elder,
            Persona,
        ):
            await session.execute(delete(model))
    await seed_sql(sessions)
    yield sessions
    await engine.dispose()


@pytest.fixture
def repo(factory: async_sessionmaker[AsyncSession]) -> SqlPlatformRepository:
    return SqlPlatformRepository(factory)


@pytest_asyncio.fixture
async def session(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    async with factory() as session:
        yield session


async def _elders(session: AsyncSession, scope: Select[str | None]) -> set[str]:
    # ★ scope 的列本身可空（is_not(None) 已在 SQL 过滤），这里再兜一次类型
    return {elder for elder in (await session.scalars(scope)).all() if elder is not None}


def _device(elder_id: str | None) -> AuthContext:
    return AuthContext(
        actor_id="pad_demo_01" if elder_id else "pad_demo_02",
        role="device",
        device_id="pad_demo_01" if elder_id else "pad_demo_02",
        room_id="room_a" if elder_id else "room_b",
        elder_id=elder_id,
        identity_mode="verified" if elder_id else "generic",
    )


async def test_device_scope_covers_own_elder(
    repo: SqlPlatformRepository, session: AsyncSession
) -> None:
    """verified 设备看得到自己那位：list_plans 的 roles 含 device，这条不通就是首页空表。"""
    assert await _elders(session, repo.active_elder_scope(_device("elder_demo_a"))) == {
        "elder_demo_a"
    }


async def test_generic_device_scope_is_empty(
    repo: SqlPlatformRepository, session: AsyncSession
) -> None:
    """未锁定身份的平板不该拿到任何个人数据（与"generic 不读个人记录"一致）。"""
    assert await _elders(session, repo.active_elder_scope(_device(None))) == set()


async def test_staff_scope_follows_building(
    repo: SqlPlatformRepository, session: AsyncSession
) -> None:
    """护工按楼栋：1号楼护工看得到王奶奶，看不到 2 号楼的人。"""
    staff = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")
    elders = await _elders(session, repo.active_elder_scope(staff))
    assert elders == {"elder_demo_a"}

    other = AuthContext(actor_id="staff_demo_b", role="staff", identity_mode="generic")
    assert "elder_demo_a" not in await _elders(session, repo.active_elder_scope(other))


async def test_doctor_scope_follows_access_binding(
    repo: SqlPlatformRepository, session: AsyncSession
) -> None:
    """医生按授权关系：seed 里 doctor_demo_a 只授了 elder_demo_a。"""
    doctor = AuthContext(actor_id="doctor_demo_a", role="doctor", identity_mode="generic")
    assert await _elders(session, repo.active_elder_scope(doctor)) == {"elder_demo_a"}


async def test_scope_is_live_after_revoke(
    repo: SqlPlatformRepository, session: AsyncSession
) -> None:
    """撤销授权后同一 scope 立即收窄：scope 是 SQL 表达式不是快照，防缓存式越权。"""
    doctor = AuthContext(actor_id="doctor_demo_a", role="doctor", identity_mode="generic")
    assert await _elders(session, repo.active_elder_scope(doctor)) == {"elder_demo_a"}

    binding = await repo.get_active_binding_for("doctor_demo_a")
    assert binding is not None
    await repo.revoke_access_binding(binding["binding_id"])

    assert await _elders(session, repo.active_elder_scope(doctor)) == set()
