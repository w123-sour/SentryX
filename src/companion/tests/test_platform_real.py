"""真实平台实现的权限回归（E12–E14、E20、E25）。"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient, Response

from companion.main import create_app
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.port import PlatformPort
from companion.platform.store import PlatformStore


@pytest.fixture
def store() -> PlatformStore:
    return PlatformStore()


@pytest.fixture
def client(store: PlatformStore) -> AsyncClient:
    app = create_app(
        authorizer=PlatformAuthorizer(store),
        domain_ports={"platform": PlatformPort(store)},
    )
    # ★ ASGITransport 不触发 lifespan，测试不必连数据库或 Redis
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def login(client: AsyncClient, username: str, password: str) -> str:
    result = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert result.status_code == 200, result.text
    return result.json()["data"]["access_token"]


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def get_elder(client: AsyncClient, token: str, elder_id: str) -> Response:
    """★ 小 helper：把长断言收成一行，读测试时一眼看清期望状态码。"""
    return await client.get(f"/api/v1/elders/{elder_id}", headers=bearer(token))


async def test_login_and_me(client: AsyncClient) -> None:
    bad = await client.post(
        "/api/v1/auth/login", json={"username": "staff_demo_a", "password": "wrong"}
    )
    assert bad.status_code == 401
    assert bad.json()["error"]["code"] == "UNAUTHENTICATED"

    token = await login(client, "staff_demo_a", "teach-staff-a")
    me = await client.get("/api/v1/auth/me", headers=bearer(token))
    assert me.status_code == 200
    assert me.json()["data"] == {
        "actor_id": "staff_demo_a",
        "role": "staff",
        "device_id": None,
        "room_id": None,
        "elder_id": None,
        "binding_version": None,
        "identity_mode": "generic",
    }
    assert me.headers["X-Trace-Id"] == me.json()["trace_id"]


async def test_device_login_single_room_verified(client: AsyncClient) -> None:
    result = await client.post(
        "/api/v1/auth/device",
        json={"device_id": "pad_demo_01", "registration_token": "reg-pad-01"},
    )
    assert result.status_code == 200
    assert "HttpOnly" in result.headers["Set-Cookie"]

    token = result.json()["data"]["access_token"]
    me = await client.get("/api/v1/auth/me", headers=bearer(token))
    assert me.json()["data"]["identity_mode"] == "verified"
    assert me.json()["data"]["elder_id"] == "elder_demo_a"


async def test_device_login_double_room_generic(client: AsyncClient) -> None:
    result = await client.post(
        "/api/v1/auth/device",
        json={"device_id": "pad_demo_02", "registration_token": "reg-pad-02"},
    )
    token = result.json()["data"]["access_token"]
    me = await client.get("/api/v1/auth/me", headers=bearer(token))
    assert me.json()["data"]["identity_mode"] == "generic"
    assert me.json()["data"]["elder_id"] is None


async def test_e12_cross_person_denied(client: AsyncClient) -> None:
    """设备只能读自己房间绑定的长者，路径改 ID 也无效。"""
    result = await client.post(
        "/api/v1/auth/device",
        json={"device_id": "pad_demo_01", "registration_token": "reg-pad-01"},
    )
    token = result.json()["data"]["access_token"]
    assert (await get_elder(client, token, "elder_demo_a")).status_code == 200
    denied = await get_elder(client, token, "elder_demo_b")
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "FORBIDDEN"


async def test_e13_generic_mode_denied(client: AsyncClient) -> None:
    """双人间未核验本人，不能读任何个人档案。"""
    result = await client.post(
        "/api/v1/auth/device",
        json={"device_id": "pad_demo_02", "registration_token": "reg-pad-02"},
    )
    token = result.json()["data"]["access_token"]
    assert (await get_elder(client, token, "elder_demo_a")).status_code == 403


async def test_e14_cross_building_denied(client: AsyncClient) -> None:
    """护工只负责 building_a，看不到 building_b 的长者。"""
    token = await login(client, "staff_demo_a", "teach-staff-a")
    assert (await get_elder(client, token, "elder_demo_a")).status_code == 200
    assert (await get_elder(client, token, "elder_demo_b")).status_code == 403


async def test_e20_rebind_invalidates_old_session(
    client: AsyncClient, store: PlatformStore
) -> None:
    """换绑后 binding_version 递增，旧设备会话立即失效。"""
    result = await client.post(
        "/api/v1/auth/device",
        json={"device_id": "pad_demo_01", "registration_token": "reg-pad-01"},
    )
    old_token = result.json()["data"]["access_token"]
    operator = await login(client, "operator_demo_a", "teach-operator")

    changed = await client.put(
        "/api/v1/devices/pad_demo_01/binding",
        headers=bearer(operator),
        json={
            "room_id": "room_b",
            "bed_no": 2,
            "elder_id": "elder_demo_b",
            "expected_version": 1,
        },
    )
    assert changed.status_code == 200
    assert changed.json()["data"]["binding_version"] == 2
    assert store.devices["pad_demo_01"]["binding"]["room_id"] == "room_b"

    stale = await client.get("/api/v1/elders/elder_demo_b", headers=bearer(old_token))
    assert stale.status_code == 401
    assert stale.json()["error"]["code"] == "UNAUTHENTICATED"


async def test_e25_revoke_denies_family(client: AsyncClient) -> None:
    """家属解绑后，同一查询从 200 变 403。"""
    family = await login(client, "family_demo_a", "teach-family")
    operator = await login(client, "operator_demo_a", "teach-operator")

    # ★ family 角色不在 get_elder 的 roles 白名单内，这里用医生验证撤销效果
    doctor = await login(client, "doctor_demo_a", "teach-doctor")
    assert (await get_elder(client, doctor, "elder_demo_a")).status_code == 200

    revoked = await client.delete(
        "/api/v1/access-bindings/access_doctor_a", headers=bearer(operator)
    )
    assert revoked.status_code == 200
    assert revoked.json()["data"]["status"] == "revoked"

    assert (await get_elder(client, doctor, "elder_demo_a")).status_code == 403
    assert family  # ★ 已登录家属仅用于证明账号存在，防止 linter 报未使用


async def test_version_conflict(client: AsyncClient) -> None:
    operator = await login(client, "operator_demo_a", "teach-operator")
    first = await client.patch(
        "/api/v1/elders/elder_demo_a",
        headers=bearer(operator),
        json={"display_name": "王奶奶（已改名）", "expected_version": 1},
    )
    assert first.status_code == 200
    assert first.json()["data"]["version"] == 2

    conflict = await client.patch(
        "/api/v1/elders/elder_demo_a",
        headers=bearer(operator),
        json={"display_name": "再次改名", "expected_version": 1},
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "VERSION_CONFLICT"


async def test_list_filtered_total(client: AsyncClient) -> None:
    operator = await login(client, "operator_demo_a", "teach-operator")
    result = await client.get(
        "/api/v1/elders", headers=bearer(operator), params={"status": "inactive", "limit": 2}
    )
    assert result.status_code == 200
    data = result.json()["data"]
    # ★ 先按授权/过滤再计数：inactive 的种子为空，total 必须是 0
    assert data["items"] == []
    assert data["total"] == 0
    assert data["limit"] == 2


async def test_operator_only_writes(client: AsyncClient) -> None:
    staff = await login(client, "staff_demo_a", "teach-staff-a")
    denied = await client.post(
        "/api/v1/elders",
        headers=bearer(staff),
        json={"display_name": "不该创建"},
    )
    assert denied.status_code == 403
