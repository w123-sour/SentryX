"""平台域资源级边界回归（Day03）：停用 / 缩容 / 撤销 / 过期 / 重复授权 / 版本不符。

双夹具复用 test_platform_real 的 repo / client，内存与真库跑同一批用例，
保证权限撤销与状态变更语义在两种实现下不漂移。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from companion.platform.repository import PlatformRepository
from companion.platform.store import PlatformStore

# ★ 导入即注册双夹具；client/repo 只作夹具参数出现，豁免见 pyproject per-file-ignores
from companion.tests.test_platform_real import bearer, client, login, repo


async def test_inactive_device_login_denied(client: AsyncClient) -> None:
    """设备停用后登记凭证也换不到会话（401）。"""
    operator = await login(client, "operator_demo_a", "teach-operator")
    patched = await client.patch(
        "/api/v1/devices/pad_demo_03",
        headers=bearer(operator),
        json={"status": "inactive", "expected_version": 1},
    )
    assert patched.status_code == 200
    denied = await client.post(
        "/api/v1/auth/device",
        json={"device_id": "pad_demo_03", "registration_token": "reg-pad-03"},
    )
    assert denied.status_code == 401


async def test_room_shrink_conflict(client: AsyncClient) -> None:
    """缩容到影响已占用床位时拒绝 409，不能静默挤掉设备。"""
    operator = await login(client, "operator_demo_a", "teach-operator")
    bound = await client.put(
        "/api/v1/devices/pad_demo_03/binding",
        headers=bearer(operator),
        json={"room_id": "room_b", "bed_no": 2, "elder_id": None, "expected_version": 1},
    )
    assert bound.status_code == 200
    conflict = await client.patch(
        "/api/v1/rooms/room_b",
        headers=bearer(operator),
        json={"bed_count": 1, "expected_version": 1},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "STATE_CONFLICT"


async def test_revoke_staff_building_denies(client: AsyncClient) -> None:
    """撤销护工楼栋授权后，同一查询从 200 变 403（即时生效）。"""
    staff = await login(client, "staff_demo_a", "teach-staff-a")
    operator = await login(client, "operator_demo_a", "teach-operator")
    assert (
        await client.get("/api/v1/elders/elder_demo_a", headers=bearer(staff))
    ).status_code == 200
    revoked = await client.delete(
        "/api/v1/access-bindings/access_staff_a", headers=bearer(operator)
    )
    assert revoked.status_code == 200
    assert (
        await client.get("/api/v1/elders/elder_demo_a", headers=bearer(staff))
    ).status_code == 403


async def test_expired_session_denied(client: AsyncClient, repo: PlatformRepository) -> None:
    """会话过期后 Bearer 立即 401；内存改 expires、真库 UPDATE 该行。"""
    token = await login(client, "staff_demo_a", "teach-staff-a")
    past = datetime.now(UTC) - timedelta(seconds=1)
    if isinstance(repo, PlatformStore):
        repo.sessions[token].expires_at = past
    else:
        engine = create_async_engine(os.environ["TEST_DATABASE_URL"])
        async with engine.begin() as conn:
            await conn.execute(
                text("update platform_sessions set expires_at = :ts where token = :t"),
                {"ts": past, "t": hashlib.sha256(token.encode()).hexdigest()},
            )
        await engine.dispose()
    me = await client.get("/api/v1/auth/me", headers=bearer(token))
    assert me.status_code == 401


async def test_duplicate_active_access_conflict_then_recreate(client: AsyncClient) -> None:
    """重复 active 授权 409；撤销后同范围可重建。"""
    operator = await login(client, "operator_demo_a", "teach-operator")
    body = {
        "actor_id": "staff_demo_a",
        "role": "staff",
        "building_id": "building_a",
        "elder_id": None,
    }
    duplicate = await client.post("/api/v1/access-bindings", headers=bearer(operator), json=body)
    assert duplicate.status_code == 409
    revoked = await client.delete(
        "/api/v1/access-bindings/access_staff_a", headers=bearer(operator)
    )
    assert revoked.status_code == 200
    recreated = await client.post("/api/v1/access-bindings", headers=bearer(operator), json=body)
    assert recreated.status_code == 200
    assert recreated.json()["data"]["status"] == "active"


async def test_bind_version_mismatch(client: AsyncClient) -> None:
    """绑定带错 expected_version 时 409，不写任何绑定。"""
    operator = await login(client, "operator_demo_a", "teach-operator")
    conflict = await client.put(
        "/api/v1/devices/pad_demo_01/binding",
        headers=bearer(operator),
        json={
            "room_id": "room_a",
            "bed_no": 1,
            "elder_id": "elder_demo_a",
            "expected_version": 99,
        },
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "VERSION_CONFLICT"
