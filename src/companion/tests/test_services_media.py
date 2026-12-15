"""媒体域红测：Day02 检索注入分发/角色拒绝/缺实现 fail-closed；Day03 过滤/播放授权/进度三态。"""

import re
from collections.abc import Iterable, Mapping
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from companion.config import Settings
from companion.contracts.ports import AuthContext, DeviceLoginIn, LoginIn, LoginOut, PersonaRef
from companion.main import create_app
from companion.platform.stream import verify_stream_token
from companion.services.api import Media


class FakeAuth:
    async def persona_for(self, actor: AuthContext) -> PersonaRef | None:
        return None

    async def authenticate(self, token: str) -> AuthContext | None:
        if token == "device-fixture":
            return AuthContext(
                actor_id="pad_demo_01",
                role="device",
                device_id="pad_demo_01",
                room_id="room_a",
                identity_mode="generic",
            )
        if token == "device-verified-fixture":
            return AuthContext(
                actor_id="pad_demo_01",
                role="device",
                device_id="pad_demo_01",
                room_id="room_a",
                elder_id="elder_demo_a",
                identity_mode="verified",
            )
        if token == "family-fixture":
            return AuthContext(actor_id="family_demo_a", role="family", identity_mode="generic")
        if token == "operator-fixture":
            return AuthContext(actor_id="ops_demo_01", role="operator", identity_mode="generic")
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


# ---------------------------------------------------------------------------
# Day03 红测：检索过滤 / 播放授权 / 进度三态
# ---------------------------------------------------------------------------

PROGRESS_URL = "/api/v1/media/media_opera_01/progress"
VERIFIED_HEADERS = {"Authorization": "Bearer device-verified-fixture"}
GENERIC_HEADERS = {"Authorization": "Bearer device-fixture"}


def media_app(
    items: Iterable[Media],
    revoked_licenses: Iterable[str] = (),
    assets: Mapping[str, bytes] | None = None,
) -> FastAPI:
    """装配注入内存仓储的 app；revoked_licenses 模拟授权撤销/过期的素材。"""
    from companion.services.port import ServicesPort
    from companion.services.repos import MediaRepo

    return create_app(
        authorizer=FakeAuth(),
        domain_ports={
            "services": ServicesPort(
                repo=MediaRepo(items, revoked_licenses=revoked_licenses, assets=assets)
            )
        },
    )


async def test_search_filters_by_genre_era_q() -> None:
    """genre/era/q 过滤叠加 limit/offset 分页；total 在过滤之后计数。"""
    app = media_app(seed_media())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        url = "/api/v1/media/search"
        by_genre = await client.get(url, params={"genre": "黄梅戏"}, headers=GENERIC_HEADERS)
        by_era = await client.get(url, params={"era": "1980s"}, headers=GENERIC_HEADERS)
        by_q = await client.get(url, params={"q": "天仙配"}, headers=GENERIC_HEADERS)
        paged = await client.get(url, params={"limit": 2, "offset": 1}, headers=GENERIC_HEADERS)
    assert all(r.status_code == 200 for r in (by_genre, by_era, by_q, paged))
    genre_data = by_genre.json()["data"]
    assert {item["media_id"] for item in genre_data["items"]} == {
        "media_opera_01",
        "media_opera_02",
    }
    assert genre_data["total"] == 2
    era_data = by_era.json()["data"]
    assert {item["media_id"] for item in era_data["items"]} == {"media_movie_01"}
    assert era_data["total"] == 1  # draft 的 1980s 影片先被过滤，不参与计数
    q_data = by_q.json()["data"]
    assert [item["media_id"] for item in q_data["items"]] == ["media_opera_01"]
    assert q_data["total"] == 1
    paged_data = paged.json()["data"]
    assert [item["media_id"] for item in paged_data["items"]] == [
        "media_opera_02",
        "media_movie_01",
    ]
    assert (paged_data["total"], paged_data["limit"], paged_data["offset"]) == (3, 2, 1)


async def test_search_excludes_disabled_and_unlicensed() -> None:
    """disabled 与授权失效素材检索不可见；total 只计过滤后的结果。"""
    items = [
        *seed_media(),
        Media(
            media_id="media_opera_03",
            media_type="opera",
            title="窦娥冤",
            genre="黄梅戏",
            duration_seconds=3000,
            license_ref="lic_demo_05",
            status="disabled",
            version=1,
        ),
        Media(
            media_id="media_movie_03",
            media_type="movie",
            title="小城之春",
            era="1940s",
            duration_seconds=4800,
            license_ref="lic_demo_06",
            status="published",
            version=1,
        ),
    ]
    app = media_app(items, revoked_licenses={"lic_demo_06"})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        result = await client.get("/api/v1/media/search", headers=GENERIC_HEADERS)
    assert result.status_code == 200
    data = result.json()["data"]
    assert {item["media_id"] for item in data["items"]} == {
        "media_opera_01",
        "media_opera_02",
        "media_movie_01",
    }
    assert data["total"] == 3


async def test_search_no_match_empty_page() -> None:
    """无匹配返回空页而非报错；响应形状与冻结样例 media_search_empty 全等（样例即测试）。"""
    from companion.tests.test_services_contract import HTTP_SAMPLES

    app = media_app(seed_media())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        result = await client.get(
            "/api/v1/media/search",
            params={"q": "不存在的片名"},
            headers=GENERIC_HEADERS,
        )
    assert result.status_code == 200
    sample = HTTP_SAMPLES["media_search_empty"]["response"]
    assert isinstance(sample, dict)
    assert result.json()["data"] == sample["data"]


async def test_playback_returns_grant() -> None:
    """published 素材发播放授权：恰好五键，URL 指向本端点音频模式，不含服务器文件路径。"""
    app = media_app(seed_media())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        result = await client.get("/api/v1/media/media_opera_01/playback", headers=GENERIC_HEADERS)
    assert result.status_code == 200
    data = result.json()["data"]
    assert set(data) == {
        "media_id",
        "playback_session_id",
        "playback_url",
        "expires_at",
        "content_type",
    }
    assert data["media_id"] == "media_opera_01"
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", data["playback_session_id"])
    assert data["playback_url"].startswith("/stream/media_opera_01?token=")
    token = data["playback_url"].split("?token=")[1]
    payload = verify_stream_token(token, stream_jwt_secret=Settings().stream_jwt_secret)
    assert payload["media_id"] == "media_opera_01"
    assert payload["device_id"] == "pad_demo_01"
    assert re.search(r"[A-Za-z]:[\\/]", result.text) is None


async def test_playback_rejects_draft() -> None:
    """draft 与授权失效素材不发授权：发布状态与授权双重过滤，缺一不可。"""
    items = [
        *seed_media(),
        Media(
            media_id="media_movie_03",
            media_type="movie",
            title="小城之春",
            era="1940s",
            duration_seconds=4800,
            license_ref="lic_demo_06",
            status="published",
            version=1,
        ),
    ]
    app = media_app(items, revoked_licenses={"lic_demo_06"})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        draft = await client.get("/api/v1/media/media_movie_02/playback", headers=GENERIC_HEADERS)
        revoked = await client.get("/api/v1/media/media_movie_03/playback", headers=GENERIC_HEADERS)
    assert draft.status_code == 404
    assert draft.json()["error"]["code"] == "NOT_FOUND"
    assert revoked.status_code == 404
    assert revoked.json()["error"]["code"] == "NOT_FOUND"


async def test_playback_format_audio_streams_asset() -> None:
    """format=audio 走 binary 透传通道返回素材字节；没有素材内容就如实 404，不造假。"""
    app = media_app(seed_media(), assets={"media_opera_01": b"RIFF-fixture-wav-bytes"})
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        played = await client.get(
            "/api/v1/media/media_opera_01/playback",
            params={"format": "audio"},
            headers=GENERIC_HEADERS,
        )
        missing = await client.get(
            "/api/v1/media/media_movie_01/playback",
            params={"format": "audio"},
            headers=GENERIC_HEADERS,
        )
    assert played.status_code == 200
    assert played.headers["content-type"].startswith("audio/wav")
    assert played.content == b"RIFF-fixture-wav-bytes"
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "NOT_FOUND"


async def test_progress_sequence_idempotent() -> None:
    """同 sequence 同载荷重放幂等：第二次原样返回第一次的结果。"""
    payload = {"playback_session_id": "pbs_demo_01", "position_seconds": 120, "sequence": 2}
    app = media_app(seed_media())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        first = await client.put(PROGRESS_URL, json=payload, headers=VERIFIED_HEADERS)
        second = await client.put(PROGRESS_URL, json=payload, headers=VERIFIED_HEADERS)
    assert first.status_code == 200
    assert second.status_code == 200
    data = first.json()["data"]
    assert data == second.json()["data"]
    assert data["playback_session_id"] == "pbs_demo_01"
    assert data["position_seconds"] == 120
    assert data["sequence"] == 2


async def test_progress_out_of_order_ignored() -> None:
    """旧 sequence 逆序到达直接忽略，返回已存的最新进度。"""
    app = media_app(seed_media())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        stored = await client.put(
            PROGRESS_URL,
            json={"playback_session_id": "pbs_demo_01", "position_seconds": 300, "sequence": 3},
            headers=VERIFIED_HEADERS,
        )
        late = await client.put(
            PROGRESS_URL,
            json={"playback_session_id": "pbs_demo_01", "position_seconds": 50, "sequence": 1},
            headers=VERIFIED_HEADERS,
        )
    assert stored.status_code == 200
    assert late.status_code == 200
    assert late.json()["data"] == stored.json()["data"]
    assert late.json()["data"]["sequence"] == 3


async def test_progress_conflict_409() -> None:
    """同 sequence 不同载荷是冲突不是幂等：409 + IDEMPOTENCY_CONFLICT。"""
    app = media_app(seed_media())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        first = await client.put(
            PROGRESS_URL,
            json={"playback_session_id": "pbs_demo_01", "position_seconds": 100, "sequence": 5},
            headers=VERIFIED_HEADERS,
        )
        clash = await client.put(
            PROGRESS_URL,
            json={"playback_session_id": "pbs_demo_01", "position_seconds": 200, "sequence": 5},
            headers=VERIFIED_HEADERS,
        )
    assert first.status_code == 200
    assert clash.status_code == 409
    assert clash.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


async def test_progress_position_bounds() -> None:
    """position_seconds 为负或超过素材时长（5400 秒）都校验拒绝。"""
    app = media_app(seed_media())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        too_far = await client.put(
            PROGRESS_URL,
            json={"playback_session_id": "pbs_demo_01", "position_seconds": 99999, "sequence": 1},
            headers=VERIFIED_HEADERS,
        )
        negative = await client.put(
            PROGRESS_URL,
            json={"playback_session_id": "pbs_demo_01", "position_seconds": -1, "sequence": 1},
            headers=VERIFIED_HEADERS,
        )
    assert too_far.status_code == 422
    assert too_far.json()["error"]["code"] == "VALIDATION_ERROR"
    assert negative.status_code == 422
    assert negative.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_generic_mode_plays_without_saving_progress() -> None:
    """通用模式只保留公共点播：能拿播放授权，但不落个人进度（写进度被拒）。"""
    app = media_app(seed_media())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        play = await client.get("/api/v1/media/media_opera_01/playback", headers=GENERIC_HEADERS)
        progress = await client.put(
            PROGRESS_URL,
            json={"playback_session_id": "pbs_demo_01", "position_seconds": 60, "sequence": 1},
            headers=GENERIC_HEADERS,
        )
    assert play.status_code == 200
    assert progress.status_code == 403
    assert progress.json()["error"]["code"] == "FORBIDDEN"


# ---------------------------------------------------------------------------
# Day03 收尾补钉：check_playable 直调合同 + 授权素材清单守卫（口径变更三件套）
# ---------------------------------------------------------------------------

ASSET_MANIFEST: list[dict[str, object]] = [
    {
        "media_id": "media_opera_beijing_01",
        "media_type": "opera",
        "title": "京剧·武生亮相",
        "genre": "京剧",
        "duration_seconds": 10,
        "license_ref": "lic_ai_teaching_01",
        "status": "published",
        "version": 1,
    },
    {
        "media_id": "media_opera_kunqu_01",
        "media_type": "opera",
        "title": "昆曲·水袖",
        "genre": "昆曲",
        "duration_seconds": 10,
        "license_ref": "lic_ai_teaching_01",
        "status": "published",
        "version": 1,
    },
    {
        "media_id": "media_movie_old_01",
        "media_type": "movie",
        "title": "老电影·竖屏胶片风格",
        "era": "老电影风格",
        "duration_seconds": 10,
        "license_ref": "lic_ai_teaching_01",
        "status": "published",
        "version": 1,
    },
    {
        "media_id": "media_movie_old_02",
        "media_type": "movie",
        "title": "老电影·横屏胶片风格",
        "era": "老电影风格",
        "duration_seconds": 10,
        "license_ref": "lic_ai_teaching_01",
        "status": "published",
        "version": 1,
    },
]

# media_id → public/ 下真实文件名（check_playable 的 asset_ref 约定，PR#37）
ASSET_FILES: dict[str, str] = {
    "media_opera_beijing_01": "01_京剧武生亮相_16x9_10s.mp4",
    "media_opera_kunqu_01": "02_昆曲水袖_9x16_10s.mp4",
    "media_movie_old_01": "03_竖屏老电影_9x16_10s.mp4",
    "media_movie_old_02": "04_横屏老电影_16x9_10s.mp4",
}


def test_asset_manifest_validates_into_media() -> None:
    """授权素材清单逐条过 Media DTO，且映射↔清单↔磁盘文件三方全等（清单即测试）。"""
    for raw in ASSET_MANIFEST:
        item = Media.model_validate(raw)
        assert item.duration_seconds == 10
        assert item.license_ref == "lic_ai_teaching_01"
    assert set(ASSET_FILES) == {raw["media_id"] for raw in ASSET_MANIFEST}
    public_dir = Path(__file__).resolve().parents[3] / "public"
    for name in ASSET_FILES.values():
        assert (public_dir / name).is_file(), name


async def test_check_playable_direct_contract() -> None:
    """check_playable 直调：可播回五键记录，draft/撤销/不存在一律 None（红线在 services 收口）。"""
    from companion.main import _MockServicesPort
    from companion.services.port import ServicesPort
    from companion.services.repos import MediaRepo

    actor = AuthContext(actor_id="stream-anon", role="operator", identity_mode="generic")
    port = ServicesPort(
        repo=MediaRepo(
            seed_media(),
            revoked_licenses={"lic_demo_03"},
            asset_refs={
                "media_opera_01": "01_京剧武生亮相_16x9_10s.mp4",
                "media_movie_01": "04_横屏老电影_16x9_10s.mp4",
                "media_movie_02": "03_竖屏老电影_9x16_10s.mp4",
            },
        )
    )
    ok = await port.execute("check_playable", actor, {"media_id": "media_opera_01"})
    assert isinstance(ok, dict)
    assert set(ok) == {"media_id", "status", "license_ref", "asset_ref", "content_type"}
    assert ok["status"] == "published"
    assert ok["asset_ref"] == "01_京剧武生亮相_16x9_10s.mp4"
    # 授权撤销（lic_demo_03 → media_movie_01）与 draft（media_movie_02）→ None
    assert await port.execute("check_playable", actor, {"media_id": "media_movie_01"}) is None
    assert await port.execute("check_playable", actor, {"media_id": "media_movie_02"}) is None
    # 资产缺失（media_opera_02 已发布但无 asset_ref）→ None（不可播任意原因收口）
    assert await port.execute("check_playable", actor, {"media_id": "media_opera_02"}) is None
    assert await port.execute("check_playable", actor, {"media_id": "media_nope"}) is None
    # 跨域双侧守卫：mock 与真实现返回键集全等（任一侧漂移即红）
    mock_result = await _MockServicesPort().execute(
        "check_playable", actor, {"media_id": "media_opera_01"}
    )
    assert isinstance(mock_result, dict)
    assert set(mock_result) == set(ok)


# ---------------------------------------------------------------------------
# Day05 补课（2026-12-11）：create_media / update_media——operator 运营维护
# 口径 Day01 已冻结：乐观锁 expected_version、并发/重试不得覆盖新版本、未知素材不能发布
# ---------------------------------------------------------------------------

import pytest  # noqa: E402

from companion.platform.http import ContractError  # noqa: E402
from companion.services.api import MediaCreate, MediaPatch  # noqa: E402

OPERATOR = AuthContext(actor_id="ops_demo_01", role="operator", identity_mode="generic")


async def test_operator_creates_media() -> None:
    """operator 创建素材 → Media（version=1、默认 draft、media_id 合法）；非 operator → 403。"""
    from companion.services.port import ServicesPort
    from companion.services.repos import MediaRepo

    port = ServicesPort(repo=MediaRepo())
    created = await port.execute(
        "create_media",
        OPERATOR,
        {
            "body": MediaCreate(
                media_type="movie",
                title="祝福",
                duration_seconds=5400,
                license_ref="lic_demo_05",
                asset_ref="04_横屏老电影_16x9_10s.mp4",
            )
        },
    )
    assert isinstance(created, Media)
    assert created.version == 1 and created.status == "draft"
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", created.media_id)
    # 运营维护是 operator 专属（业务层二次执行，对齐 E20 教训）
    device = AuthContext(
        actor_id="pad_demo_01", role="device", device_id="pad_demo_01", identity_mode="generic"
    )
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "create_media",
            device,
            {
                "body": MediaCreate(
                    media_type="movie",
                    title="越权片",
                    duration_seconds=600,
                    license_ref="lic_demo_05",
                    asset_ref="a.mp4",
                )
            },
        )
    assert failure.value.status_code == 403 and failure.value.code == "FORBIDDEN"


async def test_update_media_optimistic_lock() -> None:
    """乐观锁：expected_version 命中 → version+1 应用变更；携旧版本重放 → 409 不覆盖新版本。"""
    from companion.services.api import MediaList
    from companion.services.port import ServicesPort
    from companion.services.repos import MediaRepo

    repo = MediaRepo(items=seed_media())
    port = ServicesPort(repo=repo)
    ok = await port.execute(
        "update_media",
        OPERATOR,
        {"media_id": "media_opera_01", "body": MediaPatch(expected_version=1, genre="黄梅戏经典")},
    )
    assert isinstance(ok, Media)
    assert ok.version == 2 and ok.genre == "黄梅戏经典"
    # 并发/重试携过期版本 → 409，新版本不得被覆盖
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "update_media",
            OPERATOR,
            {"media_id": "media_opera_01", "body": MediaPatch(expected_version=1, era="1950s")},
        )
    assert failure.value.status_code == 409
    current = repo.find(MediaList(q="天仙配", limit=50, offset=0)).items[0]
    assert current.version == 2 and current.genre == "黄梅戏经典" and current.era is None


async def test_update_media_unknown_asset_cannot_publish() -> None:
    """未知素材不能发布：patch 不存在的 media_id（含 status=published）→ 404，片库不凭空新增。"""
    from companion.services.api import MediaList
    from companion.services.port import ServicesPort
    from companion.services.repos import MediaRepo

    repo = MediaRepo(items=seed_media())
    port = ServicesPort(repo=repo)
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "update_media",
            OPERATOR,
            {
                "media_id": "media_nope",
                "body": MediaPatch(expected_version=1, status="published"),
            },
        )
    assert failure.value.status_code == 404 and failure.value.code == "NOT_FOUND"
    # 片库不凭空新增：未知 id 不可播不存在，可播总数不变（seed 3 条 published）
    assert repo.check_playable("media_nope") is None
    assert repo.find(MediaList(limit=50, offset=0)).total == 3


async def test_create_media_http_end_to_end() -> None:
    """HTTP 面：POST /api/v1/media（operator token）→ 200 信封；非 operator 角色 → 403 信封。"""
    app = media_app(seed_media())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://t") as client:
        payload = {
            "media_type": "movie",
            "title": "小城之春",
            "duration_seconds": 5400,
            "license_ref": "lic_demo_06",
            "asset_ref": "03_竖屏老电影_9x16_10s.mp4",
        }
        ok = await client.post(
            "/api/v1/media", json=payload, headers={"Authorization": "Bearer operator-fixture"}
        )
        assert ok.status_code == 200
        data = ok.json()["data"]
        assert data["version"] == 1 and data["status"] == "draft"
        assert re.fullmatch(r"[A-Za-z0-9_-]{1,64}", data["media_id"])
        denied = await client.post(
            "/api/v1/media", json=payload, headers={"Authorization": "Bearer device-fixture"}
        )
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "FORBIDDEN"


# ---------------------------------------------------------------------------
# Day08 红测段：/stream 旧授权 URL——素材停用/授权撤销后立即失效（播放授权红线）
# 红线："旧授权URL随素材停用或授权撤销立即失效"。此前只有"不发新授权"用例
# （test_playback_rejects_draft），本段补端点级取证：已发出的 URL 在每请求
# 重查 check_playable 下立即失效——token 不含状态，只证身份不授内容权。
# /stream 从 public/ 读真实文件（生产语义），对照组用授权素材清单真实教学素材。
# ---------------------------------------------------------------------------

from companion.services.port import ServicesPort  # noqa: E402
from companion.services.repos import MediaRepo  # noqa: E402
from companion.tests.platform_fakes import memory_platform  # noqa: E402

# TEACHING_ASSET_FILES 值之一（public/ 真实文件，check_playable 资产存在性锚定项目根）
REAL_ASSET_FILE = "01_京剧武生亮相_16x9_10s.mp4"


def stream_app() -> tuple[FastAPI, MediaRepo]:
    """/stream 端点装配：真实 platform（设备绑定重查）+ 内存 MediaRepo（真实文件映射）。"""
    _, _, platform_port = memory_platform()
    repo = MediaRepo(
        [
            Media(
                media_id="media_opera_01",
                media_type="opera",
                title="天仙配",
                genre="黄梅戏",
                duration_seconds=5400,
                license_ref="lic_demo_01",
                status="published",
                version=1,
            )
        ],
        asset_refs={"media_opera_01": REAL_ASSET_FILE},
    )
    app = create_app(
        authorizer=FakeAuth(),
        domain_ports={"platform": platform_port, "services": ServicesPort(repo=repo)},
        stream_jwt_secret=Settings().stream_jwt_secret,
    )
    return app, repo


async def test_old_stream_url_denied_after_media_disabled() -> None:
    """素材停用后旧 URL 立即失效：真实更新路径停用 → 同一 URL 403，不出字节。"""
    app, repo = stream_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        grant = await client.get("/api/v1/media/media_opera_01/playback", headers=GENERIC_HEADERS)
        assert grant.status_code == 200, grant.text
        url = grant.json()["data"]["playback_url"]
        ok = await client.get(url)
        assert ok.status_code == 200 and ok.content  # 对照：停用前可播（public/ 真实文件）
        updated, result = repo.update(
            "media_opera_01", MediaPatch(status="disabled", expected_version=1)
        )
        assert updated is not None and result == "stored"
        denied = await client.get(url)
        assert denied.status_code == 403
        assert denied.json()["error"]["message"] == "MEDIA_UNPLAYABLE"


async def test_old_stream_url_denied_after_license_revoked() -> None:
    """授权撤销后旧 URL 立即失效：撤销簿登记生效后同一 URL 403——旧授权URL绝不残留可播。"""
    app, repo = stream_app()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        grant = await client.get("/api/v1/media/media_opera_01/playback", headers=GENERIC_HEADERS)
        assert grant.status_code == 200, grant.text
        url = grant.json()["data"]["playback_url"]
        ok = await client.get(url)
        assert ok.status_code == 200 and ok.content  # 对照：撤销前可播
        # 授权撤销=撤销簿登记事件（MediaRepo 以 revoked_licenses 建模撤销/过期，无业务 API）；
        # 撤销即时生效：check_playable 每请求都读撤销簿
        repo._revoked.add("lic_demo_01")
        denied = await client.get(url)
        assert denied.status_code == 403
        assert denied.json()["error"]["message"] == "MEDIA_UNPLAYABLE"
        # 同时过检索与新授权面（发布+授权双重过滤，缺一不可）
        assert repo.check_playable("media_opera_01") is None


async def test_stream_asset_ref_path_traversal_rejected() -> None:
    """N-5 红线：asset_ref 逃出 public/ 一律 404，不读外部文件；合法素材仍可播。
    services 域注入恶意 asset_ref（assets 内存字节让 check_playable 放行），
    端点侧必须自己用锚定根挡住——不能信 services 的 asset_ref 已合法。
    """
    _, _, platform_port = memory_platform()
    evil_repo = MediaRepo(
        [
            Media(
                media_id="media_opera_01",
                media_type="opera",
                title="天仙配",
                genre="黄梅戏",
                duration_seconds=5400,
                license_ref="lic_demo_01",
                status="published",
                version=1,
            )
        ],
        assets={"media_opera_01": b"fixture"},
        asset_refs={"media_opera_01": "../README.md"},  # ★ 逃出 public/ 指向项目根真实文件
    )
    app = create_app(
        authorizer=FakeAuth(),
        domain_ports={"platform": platform_port, "services": ServicesPort(repo=evil_repo)},
        stream_jwt_secret=Settings().stream_jwt_secret,
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        grant = await client.get("/api/v1/media/media_opera_01/playback", headers=GENERIC_HEADERS)
        assert grant.status_code == 200, grant.text
        url = grant.json()["data"]["playback_url"]
        traversed = await client.get(url)
        assert traversed.status_code == 404
        assert traversed.json()["error"]["message"] == "ASSET_NOT_FOUND"
        assert b"README" not in traversed.content  # ★ 关键：外部文件内容一点都没漏

    # 对照：合法 asset_ref 照常 200，证明校验没误伤正常播放
    app_ok, _ = stream_app()
    async with AsyncClient(transport=ASGITransport(app=app_ok), base_url="https://test") as client:
        grant = await client.get("/api/v1/media/media_opera_01/playback", headers=GENERIC_HEADERS)
        ok = await client.get(grant.json()["data"]["playback_url"])
        assert ok.status_code == 200 and ok.content
