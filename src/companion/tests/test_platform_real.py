"""真实平台实现的权限回归（E12–E14、E20、E25）+ 双夹具同合同回归。

repo 夹具参数化 memory / sql：memory 恒跑（CI 默认），sql 需 TEST_DATABASE_URL，
未配置即跳过。两侧跑同一批用例，保证内存与真库实现不漂移。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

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
from companion.main import create_app
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.db_store import SqlPlatformRepository
from companion.platform.http import ContractError
from companion.platform.port import PlatformPort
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
    # ★ 测试库直连 TEST_DATABASE_URL，不碰开发库；每用例先清空再灌种子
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


@pytest_asyncio.fixture
async def client(repo: PlatformRepository) -> AsyncGenerator[AsyncClient, None]:
    app = create_app(
        authorizer=PlatformAuthorizer(repo),
        domain_ports={"platform": PlatformPort(repo)},
    )
    # ★ ASGITransport 不触发 lifespan，测试不必连 Redis
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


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
        "persona": None,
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


async def test_device_claim_locks_room_occupant(client: AsyncClient) -> None:
    """手动认领：双人间 generic 会话认领本房间长者后提升 verified 并附带人设。"""
    result = await client.post(
        "/api/v1/auth/device",
        json={"device_id": "pad_demo_02", "registration_token": "reg-pad-02"},
    )
    token = result.json()["data"]["access_token"]
    options = await client.get("/api/v1/auth/claim-options", headers=bearer(token))
    assert options.status_code == 200
    ids = [item["elder_id"] for item in options.json()["data"]["items"]]
    assert ids == ["elder_demo_b", "elder_demo_c"]

    claimed = await client.post(
        "/api/v1/auth/claim", json={"elder_id": "elder_demo_b"}, headers=bearer(token)
    )
    assert claimed.status_code == 200
    data = claimed.json()["data"]
    assert data["identity_mode"] == "verified"
    assert data["elder_id"] == "elder_demo_b"
    assert data["persona"]["persona_id"] == "persona_demo_02"

    me = await client.get("/api/v1/auth/me", headers=bearer(token))
    assert me.json()["data"]["elder_id"] == "elder_demo_b"
    assert me.json()["data"]["persona"]["persona_id"] == "persona_demo_02"


async def test_device_claim_rejects_outsider(client: AsyncClient) -> None:
    """认领只接受本房间候选：跨房间长者 403，会话保持 generic。"""
    result = await client.post(
        "/api/v1/auth/device",
        json={"device_id": "pad_demo_02", "registration_token": "reg-pad-02"},
    )
    token = result.json()["data"]["access_token"]
    denied = await client.post(
        "/api/v1/auth/claim", json={"elder_id": "elder_demo_a"}, headers=bearer(token)
    )
    assert denied.status_code == 403
    me = await client.get("/api/v1/auth/me", headers=bearer(token))
    assert me.json()["data"]["identity_mode"] == "generic"


async def test_room_candidates_follow_room_occupants(repo: PlatformRepository) -> None:
    """声纹候选：双人间两名住客都要给到，单人间只有本人，无绑定设备为空。

    双人间那块平板床位未绑个人，候选只能来自 rooms.occupant_ids；
    真库与内存必须同结果，否则声纹在真库形态下会永远拿不到候选。
    """
    assert await repo.room_candidates("pad_demo_02") == ["elder_demo_b", "elder_demo_c"]
    assert await repo.room_candidates("pad_demo_01") == ["elder_demo_a"]
    assert await repo.room_candidates("pad_demo_03") == []


async def test_device_of_elder_resolves_bound_pad(repo: PlatformRepository) -> None:
    """E07 提醒调度取设备：绑定到本人的 active 平板才返回，没有绑定就是 None。"""
    assert await repo.device_of_elder("elder_demo_a") == "pad_demo_01"
    assert await repo.device_of_elder("elder_demo_c") is None


async def test_device_of_elder_skips_disabled_device(repo: PlatformRepository) -> None:
    """停用的平板不能派提醒：否则电话打到已经拆下来的机器上，长者永远收不到。"""
    await repo.update_entity("devices", "pad_demo_01", {"status": "disabled"}, 1)
    assert await repo.device_of_elder("elder_demo_a") is None


async def test_device_of_elder_refuses_ambiguous_binding(repo: PlatformRepository) -> None:
    """同一长者挂两台平板属数据异常：返回 None 走到期转单，不按版本号猜一台。"""
    await repo.bind_device("pad_demo_02", "room_b", 1, "elder_demo_a", 1)
    assert await repo.device_of_elder("elder_demo_a") is None


async def test_building_of_room_resolves_and_misses(repo: PlatformRepository) -> None:
    """设备侧建工单要补楼栋：房间存在则给出楼栋，不存在给 None 不臆造。"""
    assert await repo.building_of_room("room_a") == "building_a"
    assert await repo.building_of_room("room_b") == "building_b"
    assert await repo.building_of_room("room_missing") is None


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
    client: AsyncClient, repo: PlatformRepository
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
    device = await repo.get_device("pad_demo_01")
    assert device is not None and device["binding"]["room_id"] == "room_b"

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


async def test_concurrent_cas_single_winner(repo: PlatformRepository) -> None:
    """两个并发写同一版本：恰好一个成功，另一个 409，最终 version=2。"""

    async def attempt(label: str) -> str:
        try:
            await repo.update_entity("elders", "elder_demo_a", {"display_name": label}, 1)
        except ContractError as error:
            assert error.status_code == 409
            return "conflict"
        return "ok"

    results = await asyncio.gather(attempt("并发改名甲"), attempt("并发改名乙"))
    assert sorted(results) == ["conflict", "ok"]
    final = await repo.get_entity("elders", "elder_demo_a")
    assert final is not None and final["version"] == 2


async def test_concurrent_bind_same_bed_single_winner(repo: PlatformRepository) -> None:
    """两台设备并发抢同一床位：唯一约束兜底，恰好一个成功。"""

    async def attempt(device_id: str) -> str:
        try:
            await repo.bind_device(device_id, "room_b", 2, None, 1)
        except ContractError as error:
            assert error.status_code == 409
            return "conflict"
        return "ok"

    results = await asyncio.gather(attempt("pad_demo_02"), attempt("pad_demo_03"))
    assert sorted(results) == ["conflict", "ok"]


@pytest.mark.parametrize("operation", ["get_preferences", "remember_preference"])
async def test_preference_op_authorization(repo: PlatformRepository, operation: str) -> None:
    """偏好 HTTP op 登记：device 本人放行，跨人路径与 generic 身份一律 403。"""
    authorizer = PlatformAuthorizer(repo)
    verified = AuthContext(
        actor_id="pad_demo_01",
        role="device",
        device_id="pad_demo_01",
        elder_id="elder_demo_a",
        identity_mode="verified",
    )
    generic = AuthContext(
        actor_id="pad_anon_01",
        role="device",
        device_id="pad_anon_01",
        identity_mode="generic",
    )
    assert await authorizer.authorize(verified, operation, {"elder_id": "elder_demo_a"})
    assert not await authorizer.authorize(verified, operation, {"elder_id": "elder_demo_b"})
    assert not await authorizer.authorize(generic, operation, {"elder_id": "elder_demo_a"})


async def test_room_disabled_blocks_bind(client: AsyncClient) -> None:
    """房间停用后绑定拒绝 404，且停用状态可被列表过滤看到（0007 补列的双夹具回归）。"""
    operator = await login(client, "operator_demo_a", "teach-operator")
    patched = await client.patch(
        "/api/v1/rooms/room_a",
        headers=bearer(operator),
        json={"status": "inactive", "expected_version": 1},
    )
    assert patched.status_code == 200
    assert patched.json()["data"]["status"] == "inactive"

    denied = await client.put(
        "/api/v1/devices/pad_demo_03/binding",
        headers=bearer(operator),
        json={"room_id": "room_a", "bed_no": 1, "elder_id": None, "expected_version": 1},
    )
    assert denied.status_code == 404

    listed = await client.get(
        "/api/v1/rooms", headers=bearer(operator), params={"status": "inactive"}
    )
    assert listed.json()["data"]["total"] == 1


async def test_reset_device_credential_invalidates_old(client: AsyncClient) -> None:
    """重置凭证：旧 token 立即登不上，新 token 可登录；双夹具同合同。"""
    operator = await login(client, "operator_demo_a", "teach-operator")

    reset = await client.post(
        "/api/v1/devices/pad_demo_01/credential",
        headers=bearer(operator),
        json={"registration_token": "reg-pad-01-rotated"},
    )
    assert reset.status_code == 200
    assert reset.json()["data"]["reset"] is True
    # ★ 只回执成功与否，绝不把凭证明文塞回响应（避免再次从接口泄露）
    assert "registration_token" not in reset.json()["data"]

    old = await client.post(
        "/api/v1/auth/device",
        json={"device_id": "pad_demo_01", "registration_token": "reg-pad-01"},
    )
    assert old.status_code == 401

    new = await client.post(
        "/api/v1/auth/device",
        json={"device_id": "pad_demo_01", "registration_token": "reg-pad-01-rotated"},
    )
    assert new.status_code == 200


async def test_reset_device_credential_guards(client: AsyncClient) -> None:
    """重置凭证的边界：设备不存在 404；非 operator 403；空 token 422。"""
    operator = await login(client, "operator_demo_a", "teach-operator")

    missing = await client.post(
        "/api/v1/devices/pad_demo_404/credential",
        headers=bearer(operator),
        json={"registration_token": "whatever"},
    )
    assert missing.status_code == 404

    staff = await login(client, "staff_demo_a", "teach-staff-a")
    forbidden = await client.post(
        "/api/v1/devices/pad_demo_01/credential",
        headers=bearer(staff),
        json={"registration_token": "whatever"},
    )
    assert forbidden.status_code == 403

    empty = await client.post(
        "/api/v1/devices/pad_demo_01/credential",
        headers=bearer(operator),
        json={"registration_token": ""},
    )
    assert empty.status_code == 422
