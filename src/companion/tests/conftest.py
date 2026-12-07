"""Historical adapter regression fixture. Never mounted by the production app."""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from companion.api.v1.health import router as health_router
from companion.api.v1.router import router as legacy_router
from companion.config import get_settings
from companion.infra.adapters.asr import MockAsrAdapter
from companion.infra.adapters.his import MockHisAdapter
from companion.infra.adapters.media import MockMediaAdapter
from companion.infra.adapters.notification import MockNotificationAdapter
from companion.infra.adapters.tts import MockTtsAdapter
from companion.rtc.peer import PeerManager
from companion.rtc.signaling import router as legacy_rtc
from companion.security.auth import IdentityType, TokenManager
from companion.security.guards import GuardViolation
from companion.security.rbac import InMemoryPermissionRepository
from companion.system_one.mock import MockClassifier

app = FastAPI()
for router in (health_router, legacy_router, legacy_rtc):
    app.include_router(router)


@app.exception_handler(GuardViolation)
async def legacy_guard_error(_: Request, error: GuardViolation) -> JSONResponse:
    return JSONResponse(
        status_code=error.status_code,
        content={"code": error.status_code, "message": error.message},
    )


@pytest.fixture(autouse=True)
def setup_app_state() -> None:
    settings = get_settings()
    app.state.settings = settings
    app.state.token_manager = TokenManager(settings)
    app.state.permission_repo = InMemoryPermissionRepository()
    app.state.classifier = MockClassifier(
        confidence_threshold=settings.system_one_confidence_threshold,
    )
    app.state.notification = MockNotificationAdapter()
    app.state.asr = MockAsrAdapter()
    app.state.tts = MockTtsAdapter()
    app.state.his = MockHisAdapter()
    app.state.media = MockMediaAdapter()
    app.state.peer_manager = PeerManager()


@pytest_asyncio.fixture
async def client() -> AsyncGenerator[AsyncClient, None]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


def device_token(elder_id: str = "elder-1") -> str:
    settings = get_settings()
    return TokenManager(settings).issue(
        IdentityType.DEVICE,
        "device-1",
        ["dialogue:personal", "health:read", "workorder:create"],
        elder_ids=[elder_id],
    )
