"""Day02 G1 红测：媒体检索注入分发、角色拒绝与缺实现 fail-closed。"""

from httpx import ASGITransport, AsyncClient

from companion.contracts.ports import AuthContext, DeviceLoginIn, LoginIn, LoginOut
from companion.main import create_app
from companion.services.api import Media


class FakeAuth:
    async def authenticate(self, token: str) -> AuthContext | None:
        if token == "device-fixture":
            return AuthContext(
                actor_id="pad_demo_01",
                role="device",
                device_id="pad_demo_01",
                room_id="room_a",
                identity_mode="generic",
            )
        if token == "family-fixture":
            return AuthContext(actor_id="family_demo_a", role="family", identity_mode="generic")
        return None

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        return True

    async def login(self, payload: LoginIn) -> LoginOut | None:
        return None

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        return None


def seed_media() -> list[Media]:
    """戏曲 2 + 电影 2，仅 3 条 published、1 条 draft。"""
    return [
        Media(
            media_id="media_opera_01",
            media_type="opera",
            title="天仙配",
            genre="黄梅戏",
            duration_seconds=5400,
            license_ref="lic_demo_01",
            status="published",
            version=1,
        ),
        Media(
            media_id="media_opera_02",
            media_type="opera",
            title="女驸马",
            genre="黄梅戏",
            duration_seconds=7200,
            license_ref="lic_demo_02",
            status="published",
            version=1,
        ),
        Media(
            media_id="media_movie_01",
            media_type="movie",
            title="庐山恋",
            era="1980s",
            duration_seconds=6000,
            license_ref="lic_demo_03",
            status="published",
            version=1,
        ),
        Media(
            media_id="media_movie_02",
            media_type="movie",
            title="城南旧事",
            era="1980s",
            duration_seconds=5400,
            license_ref="lic_demo_04",
            status="draft",
            version=1,
        ),
    ]


async def test_search_media_injected() -> None:
    """注入 ServicesPort 后只回 3 条 published，draft 不出现。"""
    from companion.services.port import ServicesPort
    from companion.services.repos import MediaRepo

    app = create_app(
        authorizer=FakeAuth(),
        domain_ports={"services": ServicesPort(repo=MediaRepo(seed_media()))},
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        result = await client.get(
            "/api/v1/media/search", headers={"Authorization": "Bearer device-fixture"}
        )
    assert result.status_code == 200
    data = result.json()["data"]
    ids = {item["media_id"] for item in data["items"]}
    assert ids == {"media_opera_01", "media_opera_02", "media_movie_01"}
    assert all(item["status"] == "published" for item in data["items"])
    assert (data["total"], data["limit"], data["offset"]) == (3, 20, 0)


async def test_search_media_unauthorized_403() -> None:
    """family 不在 search_media 可用角色里，expose 层直接 403。"""
    app = create_app(authorizer=FakeAuth())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        result = await client.get(
            "/api/v1/media/search", headers={"Authorization": "Bearer family-fixture"}
        )
    assert result.status_code == 403
    assert result.json()["error"]["code"] == "FORBIDDEN"


async def test_search_media_fail_closed_503() -> None:
    """不注入 domain_ports 时受保护路由 fail-closed 503。"""
    app = create_app(authorizer=FakeAuth())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        result = await client.get(
            "/api/v1/media/search", headers={"Authorization": "Bearer device-fixture"}
        )
    assert result.status_code == 503
    assert result.json()["error"]["code"] == "DEPENDENCY_UNAVAILABLE"
