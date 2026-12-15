"""D6① trace_id 贯通回归：HTTP header → DomainPort arguments → 响应 header/body 三处同一号。

原注释保留说明：install_http 的 add_trace 中间件在请求入口生成 request.state.trace_id，
出口回写 X-Trace-Id；expose 注册的端点在调用 DomainPort 前把 trace_id 注入 arguments。
本测试用一个捕获型 DomainPort 记录它实际收到的 trace_id，验证三处对齐、且每个请求号不同。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi import APIRouter, FastAPI
from httpx import ASGITransport, AsyncClient

from companion.contracts.models import Id
from companion.contracts.ports import AuthContext
from companion.platform.http import expose, install_http


class _CapturePort:
    """捕获型 DomainPort：记录每次 execute 收到的 arguments["trace_id"]。"""

    def __init__(self) -> None:
        self.seen: list[str] = []

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> Id:
        self.seen.append(str(arguments["trace_id"]))
        return Id("ok")


class _AllowAuthorizer:
    """测试用 allow-all：authenticate 返回一个合法 device actor，authorize 恒放行。"""

    async def authenticate(self, token: str) -> AuthContext | None:
        return AuthContext(
            actor_id="device_probe_01",
            role="device",
            device_id="pad_probe_01",
            identity_mode="generic",
        )

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        return True

    async def login(self, payload: Any) -> None:
        return None


def _build_app(port: _CapturePort) -> FastAPI:
    app = FastAPI()
    install_http(app)
    app.state.authorizer = _AllowAuthorizer()
    app.state.domain_ports = {"probe": port}
    router = APIRouter(prefix="/api/probe")
    expose(
        router,
        domain="probe",
        method="GET",
        path="/trace",
        operation="probe.trace.read",
        result=Id,
    )
    app.include_router(router)
    return app


@pytest.mark.asyncio
async def test_trace_id_header_arguments_body_aligned() -> None:
    """一次请求的 header/body/DomainPort 三处 trace_id 必须完全相同。"""
    port = _CapturePort()
    app = _build_app(port)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test"
    ) as client:
        response = await client.get(
            "/api/probe/trace", headers={"Authorization": "Bearer probe"}
        )

    assert response.status_code == 200
    header_trace = response.headers["X-Trace-Id"]
    body_trace = response.json()["trace_id"]
    assert header_trace == body_trace
    assert len(port.seen) == 1
    assert port.seen[0] == header_trace


@pytest.mark.asyncio
async def test_trace_id_fresh_per_request() -> None:
    """不同请求拿到的 trace_id 必须不同（不是全局固定值）。"""
    port = _CapturePort()
    app = _build_app(port)
    traces: list[str] = []
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://test"
    ) as client:
        for _ in range(3):
            response = await client.get(
                "/api/probe/trace", headers={"Authorization": "Bearer probe"}
            )
            traces.append(response.headers["X-Trace-Id"])

    assert len(set(traces)) == 3
    assert port.seen == traces
