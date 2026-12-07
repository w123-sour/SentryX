"""鉴权测试：三身份签发、校验、scope 拒绝。"""

from __future__ import annotations

from datetime import UTC, datetime

from httpx import AsyncClient

from companion.security.auth import IdentityType, TokenManager
from companion.security.rbac import scopes_for
from companion.tests.conftest import device_token


async def test_issue_and_use_device_token(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/device",
        json={
            "identity_type": "device",
            "subject": "device-1",
            "elder_ids": ["elder-1"],
        },
    )
    assert resp.status_code == 200
    token = resp.json()["data"]["access_token"]

    detail = await client.get(
        "/api/v1/elders/elder-1",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert detail.status_code == 200
    assert detail.json()["data"]["elder_id"] == "elder-1"


async def test_missing_token_returns_401(client: AsyncClient) -> None:
    resp = await client.get("/api/v1/elders/elder-1")
    assert resp.status_code == 401


async def test_family_token_cannot_view_health(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/family",
        json={
            "identity_type": "family",
            "subject": "family-1",
            "elder_ids": ["elder-1"],
        },
    )
    token = resp.json()["data"]["access_token"]

    resp = await client.get(
        "/api/v1/elders/elder-1",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403  # 家属只有 family_report:read，没有 health:read


async def test_staff_token_needs_elder_scope(client: AsyncClient) -> None:
    from companion.config import get_settings

    token = TokenManager(get_settings()).issue(
        IdentityType.STAFF,
        "staff-1",
        sorted(scopes_for(IdentityType.STAFF)),
        elder_ids=[],
    )
    resp = await client.get(
        "/api/v1/elders/elder-1",
        headers={"Authorization": f"Bearer {token}", "X-Elder-Id": "elder-1"},
    )
    assert resp.status_code == 403  # 未授权该长者


async def test_staff_token_requires_elder_ids(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/staff",
        json={
            "identity_type": "staff",
            "subject": "staff-1",
            "elder_ids": [],
        },
    )
    assert resp.status_code == 400


async def test_staff_token_can_access_own_elder(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/staff",
        json={
            "identity_type": "staff",
            "subject": "staff-1",
            "elder_ids": ["elder-1"],
        },
    )
    assert resp.status_code == 200
    token = resp.json()["data"]["access_token"]

    detail = await client.get(
        "/api/v1/elders/elder-1",
        headers={"Authorization": f"Bearer {token}", "X-Elder-Id": "elder-1"},
    )
    assert detail.status_code == 200


async def test_staff_token_cannot_access_other_elder(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/auth/staff",
        json={
            "identity_type": "staff",
            "subject": "staff-1",
            "elder_ids": ["elder-1"],
        },
    )
    token = resp.json()["data"]["access_token"]

    detail = await client.get(
        "/api/v1/elders/elder-2",
        headers={"Authorization": f"Bearer {token}", "X-Elder-Id": "elder-2"},
    )
    assert detail.status_code == 403  # token 里只有 elder:elder-1


async def test_expired_token_rejected(client: AsyncClient) -> None:
    from companion.config import get_settings

    token = TokenManager(get_settings()).issue(
        IdentityType.DEVICE,
        "device-1",
        ["health:read"],
        ttl_seconds=-1,
        elder_ids=["elder-1"],
    )
    resp = await client.get(
        "/api/v1/elders/elder-1",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 401


async def test_dialogue_requires_device_token(client: AsyncClient) -> None:
    resp = await client.post("/api/v1/dialogues", json={"text": "我想听越剧"})
    assert resp.status_code == 401

    resp = await client.post(
        "/api/v1/dialogues",
        json={"text": "我想听越剧"},
        headers={"Authorization": f"Bearer {device_token()}"},
    )
    assert resp.status_code == 200


async def test_token_missing_claims_returns_401(client: AsyncClient) -> None:
    """回归：签名合法但缺 typ / iat 的 token 曾抛 pydantic ValidationError 变成 500。"""
    import jwt

    from companion.config import get_settings

    settings = get_settings()
    now = int(datetime.now(tz=UTC).timestamp())
    forged = jwt.encode(
        {
            "sub": "device-1",
            "scopes": ["health:read"],
            "elder_ids": ["elder-1"],
            "exp": now + 600,
        },  # 缺 typ / iat
        settings.secret_key,
        algorithm=settings.jwt_algorithm,
    )
    resp = await client.get(
        "/api/v1/elders/elder-1",
        headers={"Authorization": f"Bearer {forged}"},
    )
    assert resp.status_code == 401
