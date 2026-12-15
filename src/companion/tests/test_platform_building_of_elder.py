"""N-2 红测：building_of_elder 多绑定歧义——memory / sql 双实现同合同。

换平板没解绑会留两条 active 绑定，原实现 .first() 随机取一条 → 工单填错楼栋、
护工按错楼栋被授权放进来。修后只认 active、多台一律 None（与 device_of_elder 同策略）。
"""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from typing import Any, cast

import pytest
import pytest_asyncio
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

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
from companion.platform.repository import PlatformRepository
from companion.platform.seed import seed_sql
from companion.platform.store import PlatformStore


@pytest_asyncio.fixture(params=["memory", "sql"])
async def repo(request: pytest.FixtureRequest) -> AsyncGenerator[PlatformRepository, None]:
    if request.param == "memory":
        yield PlatformStore()
        return
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL 未配置，跳过真库回归")
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session, session.begin():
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
    await seed_sql(factory)
    yield SqlPlatformRepository(factory)
    await engine.dispose()


async def _add_second_active_binding(repo: PlatformRepository, factory: Any = None) -> None:
    """给 elder_demo_a 挂第二台 active 设备（另一房间），制造多绑定歧义。"""
    if isinstance(repo, PlatformStore):
        repo.devices["pad_extra"] = {
            "device_id": "pad_extra",
            "label": "换房未解绑的旧平板",
            "status": "active",
            "version": 1,
            "binding": {
                "device_id": "pad_extra",
                "room_id": "room_b",
                "bed_no": 1,
                "elder_id": "elder_demo_a",
                "binding_version": 2,
            },
        }
        return
    assert factory is not None
    async with factory() as session, session.begin():
        # 种子已占用 room_b 的床位，使用独立房间，避免先触发床位唯一约束。
        session.add(Room(room_id="room_extra", building_id="building_b", bed_count=1))
        session.add(
            Device(device_id="pad_extra", label="换房未解绑的旧平板", status="active", version=1)
        )
        await session.flush()
        session.add(
            DeviceBinding(
                device_id="pad_extra",
                room_id="room_extra",
                bed_no=1,
                elder_id="elder_demo_a",
                binding_version=2,
            )
        )


async def test_single_active_binding_returns_building(repo: PlatformRepository) -> None:
    """单台 active 绑定 → 楼栋；elder_demo_a 在 room_a(building_a)。"""
    assert await repo.building_of_elder("elder_demo_a") == "building_a"


async def test_no_binding_returns_none(repo: PlatformRepository) -> None:
    """无有效绑定 → None（不是猜一个默认楼栋）。"""
    assert await repo.building_of_elder("elder_not_exist") is None


async def test_multiple_active_bindings_return_none(repo: PlatformRepository) -> None:
    """多台 active 绑定同一长者 → None，不猜（原 .first() 会随机取一条）。"""
    factory = cast("Any", repo)._factory if not isinstance(repo, PlatformStore) else None
    await _add_second_active_binding(repo, factory)
    assert await repo.building_of_elder("elder_demo_a") is None


async def test_disabled_device_not_counted(repo: PlatformRepository) -> None:
    """停用设备不算有效绑定：把唯一 active 设备停用后 → None。"""
    if isinstance(repo, PlatformStore):
        repo.devices["pad_demo_01"]["status"] = "disabled"
    else:
        factory = cast("Any", repo)._factory
        async with factory() as session, session.begin():
            device = await session.get(Device, "pad_demo_01")
            assert device is not None
            device.status = "disabled"
    assert await repo.building_of_elder("elder_demo_a") is None
