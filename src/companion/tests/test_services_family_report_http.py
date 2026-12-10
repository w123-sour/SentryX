"""家属日报 HTTP 回归：参数取 filters、不回退 actor、授权不被请求方声明绕过。

背景（PR #55 家属日报打不开，只在真库形态复现）：
`_MockServicesPort.get_daily_report` 从 arguments 根键取 elder_id，而端点声明的是
`filters=ReportFilters`，取不到就回退 `actor.elder_id`。内存仓储有
`get_active_binding_for`，家属登录会被注入 elder_id，所以本地"碰巧"返回 200；
真库仓储没有该方法，`Authorizer.login` 的 hasattr 分支不成立，家属上下文
`elder_id=None`、`identity_mode=generic`，旧写法最终 `elder_id=None` 撞
`DailyReport.check_status` 校验 → 500。

本文件用「generic 家属会话」直接复刻真库形态，锁死：按 filters 取参、200 而非 500、
换 elder_id 越权 403、缺参 422、format=audio 仍 503。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from companion.contracts.ports import AuthContext
from companion.main import _MockServicesPort, create_app
from companion.tests.platform_fakes import FakeAuth, memory_platform

BUSINESS_DATE = "2026-12-10"
OWN_ELDER = "elder_demo_a"
OTHER_ELDER = "elder_demo_b"


def build_app() -> FastAPI:
    """内存平台装配 + 真实 PlatformPort + services Mock（不碰真库）。"""
    _, authorizer, platform_port = memory_platform()
    return create_app(
        authorizer=authorizer,
        domain_ports={"platform": platform_port, "services": _MockServicesPort()},
    )


def build_generic_family_app() -> FastAPI:
    """复刻真库形态：家属会话不带 elder_id（identity_mode=generic），仅凭 filters 取长者。"""
    authorizer = FakeAuth(role="family", allow=frozenset({"get_daily_report"}))
    return create_app(authorizer=authorizer, domain_ports={"services": _MockServicesPort()})


async def login(client: AsyncClient, username: str, password: str) -> dict[str, str]:
    result = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert result.status_code == 200, result.text
    payload: dict[str, Any] = result.json()
    return {"Authorization": f"Bearer {payload['data']['access_token']}"}


async def test_generic_family_session_gets_report_not_500() -> None:
    """真库形态（actor.elder_id 为空）：200，且 elder_id 取的是 filters 的值。"""
    app = build_generic_family_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        result = await client.get(
            "/api/v1/family/reports/daily",
            headers={"Authorization": "Bearer family-generic"},
            params={"elder_id": OWN_ELDER, "business_date": BUSINESS_DATE},
        )
    assert result.status_code == 200, result.text
    data = result.json()["data"]
    assert data["elder_id"] == OWN_ELDER
    assert data["business_date"] == BUSINESS_DATE
    assert data["status"] == "ready"
    assert data["summary"]
    assert data["report_version"] >= 1


async def test_report_takes_filters_elder_id_not_actor_elder_id() -> None:
    """端口层直调：actor 自带 elder_id 也不覆盖 filters —— 请求对象只以 filters 为准。"""
    port = _MockServicesPort()
    actor = AuthContext(
        actor_id="family_demo_b",
        role="family",
        elder_id=OTHER_ELDER,
        identity_mode="verified",
    )
    from companion.services.api import ReportFilters

    report = await port.execute(
        "get_daily_report",
        actor,
        {"filters": ReportFilters(elder_id=OWN_ELDER, business_date=datetime.now(UTC).date())},
    )
    assert isinstance(report, dict)
    assert report["elder_id"] == OWN_ELDER


async def test_family_reads_own_bound_elder_report() -> None:
    """内存真装配回归：种子家属读自己绑定长者 200，不因改动退回 503/500。"""
    app = build_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        headers = await login(client, "family_demo_a", "teach-family")
        result = await client.get(
            "/api/v1/family/reports/daily",
            headers=headers,
            params={"elder_id": OWN_ELDER, "business_date": BUSINESS_DATE},
        )
    assert result.status_code == 200, result.text
    data = result.json()["data"]
    assert data["elder_id"] == OWN_ELDER
    assert data["business_date"] == BUSINESS_DATE


async def test_family_cannot_read_other_elder_by_query_id() -> None:
    """把 elder_id 换成别家长者：403，不是 200 也不是 500（查询 ID 不作授权依据）。"""
    app = build_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        headers = await login(client, "family_demo_a", "teach-family")
        result = await client.get(
            "/api/v1/family/reports/daily",
            headers=headers,
            params={"elder_id": OTHER_ELDER, "business_date": BUSINESS_DATE},
        )
    assert result.status_code == 403
    assert result.json()["error"]["message"]


async def test_report_requires_elder_id() -> None:
    """缺 elder_id 在 schema 层拦下 422，不进端口。"""
    app = build_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        headers = await login(client, "family_demo_a", "teach-family")
        result = await client.get(
            "/api/v1/family/reports/daily",
            headers=headers,
            params={"business_date": BUSINESS_DATE},
        )
    assert result.status_code == 422


async def test_audio_report_still_unavailable() -> None:
    """format=audio 与 services/port.py 同口径 503：Mock 不冒充能出声。"""
    app = build_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        headers = await login(client, "family_demo_a", "teach-family")
        result = await client.get(
            "/api/v1/family/reports/daily",
            headers=headers,
            params={"elder_id": OWN_ELDER, "business_date": BUSINESS_DATE, "format": "audio"},
        )
    assert result.status_code == 503
    assert result.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
