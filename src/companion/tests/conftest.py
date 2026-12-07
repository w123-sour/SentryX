"""测试夹具：直接装配 app.state，绕开 lifespan，不依赖真实 PG/Redis。"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from companion.config import get_settings
from companion.infra.adapters.asr import MockAsrAdapter
from companion.infra.adapters.his import MockHisAdapter
from companion.infra.adapters.media import MockMediaAdapter
from companion.infra.adapters.notification import MockNotificationAdapter
from companion.infra.adapters.tts import MockTtsAdapter
from companion.main import app
from companion.rtc.peer import PeerManager
from companion.security.auth import IdentityType, TokenManager
from companion.security.rbac import InMemoryPermissionRepository
from companion.system_one.mock import MockClassifier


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
