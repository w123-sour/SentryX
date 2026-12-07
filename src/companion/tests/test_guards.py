"""三道隔离闸门测试：会话 / 记忆 / 工具，外加身份越权。"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from companion.domain.models import MemoryChunk
from companion.security.auth import IdentityType
from companion.security.guards import (
    GuardViolation,
    RuntimeContext,
    assert_elder_access,
    assert_thread_access,
    scoped_memory_query,
    tool_elder_id,
)
from companion.tests.conftest import device_token


def _ctx(elder_id: str = "elder-1") -> RuntimeContext:
    return RuntimeContext(
        identity_type=IdentityType.DEVICE,
        subject="device-1",
        scopes=["dialogue:personal"],
        elder_id=elder_id,
    )


def test_thread_guard_allows_own_thread() -> None:
    assert_thread_access(_ctx(), "elder-1:7")


def test_thread_guard_rejects_forged_thread() -> None:
    with pytest.raises(GuardViolation) as exc:
        assert_thread_access(_ctx(), "elder-2:1")
    assert exc.value.status_code == 403


def test_memory_query_always_scoped_by_elder_id() -> None:
    stmt = scoped_memory_query(select(MemoryChunk), _ctx())
    compiled = str(stmt.compile(compile_kwargs={"literal_binds": True}))
    assert "memory_chunks.elder_id = 'elder-1'" in compiled


def test_memory_query_rejects_family_context() -> None:
    ctx = RuntimeContext(identity_type=IdentityType.FAMILY, subject="f-1", elder_id="")
    with pytest.raises(GuardViolation):
        scoped_memory_query(select(MemoryChunk), ctx)


def test_tool_ignores_model_provided_elder_id() -> None:
    assert tool_elder_id(_ctx(), "elder-2") == "elder-1"


def test_elder_access_guard() -> None:
    with pytest.raises(GuardViolation):
        assert_elder_access(_ctx(), "elder-2")


async def test_forged_thread_id_returns_403(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/dialogues",
        json={"text": "我想听越剧", "thread_id": "elder-2:1"},
        headers={"Authorization": f"Bearer {device_token()}"},
    )
    assert resp.status_code == 403
