"""登录上下文注入回归：elder_id 只来自 access_binding，不靠鸭子类型探测。

背景：`PlatformAuthorizer.login` 早前用 `hasattr(repo, "get_active_binding_for")` 探测，
而真库仓储从未实现该方法 → 探测为假 → 家属/医生登录拿不到 elder_id、
`identity_mode` 静默退化成 generic。内存仓储恰好有该方法，所以本地看不出来。

本文件与 test_platform_real 同双夹具（memory / sql），sql 需 TEST_DATABASE_URL，
未配置即跳过；两侧跑同一批用例，防止再次"只在真库失效"。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

from httpx import AsyncClient

from companion.platform.repository import PlatformRepository

# ★ 导入即注册双夹具；名称只作夹具参数出现，豁免见 pyproject per-file-ignores
from companion.tests.test_platform_real import bearer, client, login, repo


async def test_login_injects_elder_from_access_binding(client: AsyncClient) -> None:
    """家属登录注入 binding 上的 elder_id 并判 verified（真库曾静默退化成 generic）。"""
    family = await login(client, "family_demo_a", "teach-family")
    me = await client.get("/api/v1/auth/me", headers=bearer(family))
    assert me.status_code == 200
    context = me.json()["data"]
    assert context["actor_id"] == "family_demo_a"
    assert context["elder_id"] == "elder_demo_a"
    assert context["identity_mode"] == "verified"


async def test_staff_login_has_no_personal_elder(client: AsyncClient) -> None:
    """护工是楼栋绑定、elder_id 为空：登录不得凭空造出个人上下文。"""
    staff = await login(client, "staff_demo_a", "teach-staff-a")
    context = (await client.get("/api/v1/auth/me", headers=bearer(staff))).json()["data"]
    assert context["elder_id"] is None
    assert context["identity_mode"] == "generic"


async def test_revoked_binding_not_injected_on_relogin(client: AsyncClient) -> None:
    """撤销家属绑定后再登录：elder_id 为空、generic（撤销即时生效，不沿用旧关系）。"""
    operator = await login(client, "operator_demo_a", "teach-operator")
    revoked = await client.delete(
        "/api/v1/access-bindings/access_family_a", headers=bearer(operator)
    )
    assert revoked.status_code == 200

    family = await login(client, "family_demo_a", "teach-family")
    context = (await client.get("/api/v1/auth/me", headers=bearer(family))).json()["data"]
    assert context["elder_id"] is None
    assert context["identity_mode"] == "generic"


async def test_active_binding_lookup_matches_both_implementations(
    repo: PlatformRepository,
) -> None:
    """仓储层：只返回 active 关系、字段齐全；未知 actor 返回 None。"""
    staff = await repo.get_active_binding_for("staff_demo_a")
    assert staff is not None
    assert staff["role"] == "staff"
    assert staff["building_id"] == "building_a"
    assert staff["elder_id"] is None
    assert staff["status"] == "active"

    family = await repo.get_active_binding_for("family_demo_a")
    assert family is not None
    assert family["elder_id"] == "elder_demo_a"

    assert await repo.get_active_binding_for("actor_unknown") is None

    await repo.revoke_access_binding("access_family_a")
    assert await repo.get_active_binding_for("family_demo_a") is None
