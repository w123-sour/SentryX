"""U4-B `POST/DELETE /platform/voiceprints`：编排顺序、身份收敛、幂等与擦除降级。

成员 4 定的口径（0010 复核）：先 8766 enroll 成功再写库；写库 409 不做补偿删除；
撤销先提交库、再回调 8766 DELETE，擦除失败只降向量位并留 `vector_delete_pending`。
"""

from __future__ import annotations

import base64
from collections.abc import AsyncGenerator
from typing import Any

import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from companion.main import create_app
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.http import ContractError
from companion.platform.idempotency import InMemoryIdempotencyStore
from companion.platform.port import PlatformPort
from companion.platform.store import PlatformStore
from companion.platform.voiceprint_api import InMemoryVoiceprintStore, VoiceprintService

ELDER = "elder_demo_a"
OTHER = "elder_demo_b"  # 双人间另一住客 / 隔壁楼栋，用于跨人越权
PCM = b"\x01\x00" * 48_000  # 96_000 字节 = 3 秒 16k/16bit
SECRET = "test-voiceprint-secret"


class FakeSpeaker:
    """记录调用；可切换成 503 / 擦除失败，验证不落库与降级。"""

    def __init__(self, *, enroll_down: bool = False, delete_ok: bool = True) -> None:
        self.enroll_down = enroll_down
        self.delete_ok = delete_ok
        self.enrolled: list[str] = []
        self.deleted: list[str] = []
        self.next_ref: str | None = None

    async def enroll(self, voiceprint_ref: str, pcm_b64: str) -> dict[str, Any]:
        if self.enroll_down:
            raise ContractError(
                503, "VOICEPRINT_VECTOR_UNAVAILABLE", "声纹服务暂不可用，本次未写入任何声纹记录。"
            )
        assert base64.b64decode(pcm_b64)  # 传的是真 PCM，不是伪名
        self.enrolled.append(voiceprint_ref)
        self.next_ref = voiceprint_ref
        return {"enrolled": True, "model_version": "campplus-zh-cn-16k"}

    async def delete(self, voiceprint_ref: str) -> bool:
        self.deleted.append(voiceprint_ref)
        return self.delete_ok

    async def health(self) -> dict[str, Any]:
        return {"status": "ok"}


def _pcm_b64(data: bytes = PCM) -> str:
    return base64.b64encode(data).decode("ascii")


@pytest_asyncio.fixture
async def store() -> InMemoryVoiceprintStore:
    return InMemoryVoiceprintStore()


@pytest_asyncio.fixture
async def speaker() -> FakeSpeaker:
    return FakeSpeaker()


@pytest_asyncio.fixture
async def service(store: InMemoryVoiceprintStore, speaker: FakeSpeaker) -> VoiceprintService:
    return VoiceprintService(
        store=store,
        speaker=speaker,
        secret=SECRET,
        idempotency=InMemoryIdempotencyStore(),
    )


@pytest_asyncio.fixture
async def client(service: VoiceprintService) -> AsyncGenerator[AsyncClient, None]:
    repo = PlatformStore()
    app = create_app(
        authorizer=PlatformAuthorizer(repo, voiceprint_ref_secret=SECRET),
        domain_ports={"platform": PlatformPort(repo, voiceprints=service)},
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac


async def device_token(client: AsyncClient, device_id: str = "pad_demo_01") -> str:
    token = "reg-pad-01" if device_id == "pad_demo_01" else "reg-pad-02"
    result = await client.post(
        "/api/v1/auth/device", json={"device_id": device_id, "registration_token": token}
    )
    assert result.status_code == 200, result.text
    return str(result.json()["data"]["access_token"])


async def login(client: AsyncClient, username: str, password: str) -> str:
    result = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": password}
    )
    assert result.status_code == 200, result.text
    return str(result.json()["data"]["access_token"])


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def enroll(
    client: AsyncClient, token: str, *, key: str = "key-1", elder_id: str | None = None
) -> Any:
    body: dict[str, object] = {
        "pcm_b64": _pcm_b64(),
        "sample_ms": 6000,
        "consent": {"method": "voice", "note": "wo_123"},
    }
    if elder_id is not None:
        body["elder_id"] = elder_id
    return await client.post(
        "/api/v1/voiceprints",
        headers={**bearer(token), "Idempotency-Key": key},
        json=body,
    )


async def test_device_enrolls_self(client: AsyncClient, speaker: FakeSpeaker) -> None:
    """单人间已核验设备：201 级别的成功回执，ref 是伪名、向量进了 8766。"""
    token = await device_token(client)
    result = await enroll(client, token)
    assert result.status_code == 200, result.text
    data = result.json()["data"]
    assert data["elder_id"] == ELDER
    assert data["voiceprint_ref"].startswith("vpr_")
    assert "elder_demo" not in data["voiceprint_ref"]
    assert data["revoked_previous"] is False
    assert data["model_version"] == "campplus-zh-cn-16k"
    assert data["consent_id"].startswith("vpc_")
    assert speaker.enrolled == [data["voiceprint_ref"]]


async def test_reinstall_marks_revoked_previous(client: AsyncClient) -> None:
    """重注册：同一长者恒定一个 ref，旧行撤销、回执如实说撤销过。"""
    token = await device_token(client)
    first = await enroll(client, token, key="k1")
    second = await enroll(client, token, key="k2")
    assert first.json()["data"]["voiceprint_ref"] == second.json()["data"]["voiceprint_ref"]
    assert second.json()["data"]["revoked_previous"] is True


async def test_device_cannot_enroll_someone_else(
    client: AsyncClient, store: InMemoryVoiceprintStore
) -> None:
    """设备端伪造 body.elder_id：一律按上下文收敛，不认客户端传的身份。"""
    token = await device_token(client)
    result = await enroll(client, token, elder_id=OTHER)
    assert result.status_code == 200
    assert result.json()["data"]["elder_id"] == ELDER
    assert OTHER not in store._active


async def test_generic_device_is_forbidden(client: AsyncClient, speaker: FakeSpeaker) -> None:
    """双人间未核验本人（identity_mode=generic）不能操作声纹。

    403 判定在授权层就拦下（`_VOICEPRINT_OPS` 要求 device 已 verified），
    所以这里是通用 403 FORBIDDEN，不会走到编排层的 VOICEPRINT_FORBIDDEN。
    """
    token = await device_token(client, "pad_demo_02")
    result = await enroll(client, token)
    assert result.status_code == 403
    assert speaker.enrolled == []


async def test_staff_enrolls_elder_within_building(client: AsyncClient) -> None:
    token = await login(client, "staff_demo_a", "teach-staff-a")
    assert (await enroll(client, token, elder_id=ELDER)).status_code == 200


async def test_staff_cross_building_is_forbidden(client: AsyncClient) -> None:
    """护工越楼栋：资源级 403，且没有任何 8766 调用。"""
    token = await login(client, "staff_demo_a", "teach-staff-a")
    result = await enroll(client, token, elder_id=OTHER)
    assert result.status_code == 403


async def test_operator_enrolls_any_elder(client: AsyncClient) -> None:
    """运营全局：可给任意楼栋的长者注册声纹（方案 B 口径）。"""
    token = await login(client, "operator_demo_a", "teach-operator")
    result = await enroll(client, token, elder_id=OTHER)
    assert result.status_code == 200, result.text
    assert result.json()["data"]["elder_id"] == OTHER


async def test_operator_revokes_any_elder(client: AsyncClient) -> None:
    """运营全局：可撤销任意长者的声纹。"""
    operator = await login(client, "operator_demo_a", "teach-operator")
    staff = await login(client, "staff_demo_a", "teach-staff-a")
    assert (await enroll(client, staff, elder_id=ELDER)).status_code == 200
    result = await client.request(
        "DELETE",
        f"/api/v1/voiceprints/{ELDER}",
        headers=bearer(operator),
        json={"consent": {"method": "staff_token", "note": "运营巡检撤销"}},
    )
    assert result.status_code == 200
    assert result.json()["data"]["vector_deleted"] is True


async def test_family_is_forbidden(client: AsyncClient) -> None:
    """家属连角色白名单都过不去（roles=("device","staff") 先拦）。"""
    token = await login(client, "family_demo_a", "teach-family")
    result = await enroll(client, token, elder_id=ELDER)
    assert result.status_code == 403


async def test_speaker_down_leaves_nothing_in_db(
    client: AsyncClient, store: InMemoryVoiceprintStore
) -> None:
    """8766 挂了就整体 503：库里什么都不留，护工重录一次即可，不用先撤销。"""
    repo = PlatformStore()
    speaker = FakeSpeaker(enroll_down=True)
    service = VoiceprintService(
        store=store, speaker=speaker, secret=SECRET, idempotency=InMemoryIdempotencyStore()
    )
    app = create_app(
        authorizer=PlatformAuthorizer(repo, voiceprint_ref_secret=SECRET),
        domain_ports={"platform": PlatformPort(repo, voiceprints=service)},
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        token = await device_token(ac)
        result = await enroll(ac, token)
    assert result.status_code == 503
    assert result.json()["error"]["code"] == "VOICEPRINT_VECTOR_UNAVAILABLE"
    assert await store.active(ELDER) is None


async def test_idempotency_replays_same_result(client: AsyncClient, speaker: FakeSpeaker) -> None:
    """同一个 Idempotency-Key 重试：回放首次结果，不第二次 enroll、不多一条审计。"""
    token = await device_token(client)
    first = await enroll(client, token, key="stable-key")
    second = await enroll(client, token, key="stable-key")
    assert first.json()["data"] == second.json()["data"]
    assert len(speaker.enrolled) == 1


async def test_idempotency_key_reused_with_other_body_conflicts(
    client: AsyncClient,
) -> None:
    token = await device_token(client)
    assert (await enroll(client, token, key="same-key")).status_code == 200
    changed = await client.post(
        "/api/v1/voiceprints",
        headers={**bearer(token), "Idempotency-Key": "same-key"},
        json={
            "pcm_b64": _pcm_b64(b"\x02\x00" * 48_000),
            "sample_ms": 6000,
            "consent": {"method": "voice"},
        },
    )
    assert changed.status_code == 409
    assert changed.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


async def test_short_sample_is_rejected(client: AsyncClient) -> None:
    token = await device_token(client)
    result = await client.post(
        "/api/v1/voiceprints",
        headers={**bearer(token), "Idempotency-Key": "short"},
        json={"pcm_b64": _pcm_b64(b"\x01\x00" * 100), "consent": {"method": "voice"}},
    )
    assert result.status_code == 422
    assert result.json()["error"]["code"] == "VOICEPRINT_SAMPLE_INVALID"


async def test_revoke_deletes_vector_and_clears_pending(
    client: AsyncClient, store: InMemoryVoiceprintStore, speaker: FakeSpeaker
) -> None:
    """撤销：库先提交，再物理抹 8766；成功后待擦除标记清掉。"""
    token = await device_token(client)
    ref = (await enroll(client, token)).json()["data"]["voiceprint_ref"]
    result = await client.request(
        "DELETE",
        f"/api/v1/voiceprints/{ELDER}",
        headers=bearer(token),
        json={"consent": {"method": "voice", "note": "退房"}},
    )
    assert result.status_code == 200
    assert result.json()["data"]["vector_deleted"] is True
    assert speaker.deleted == [ref]
    assert await store.active(ELDER) is None
    assert store.pending_erase() == frozenset()


async def test_revoke_keeps_pending_marker_when_erase_fails(
    store: InMemoryVoiceprintStore,
) -> None:
    """擦除失败：撤销事实照样成功，只降 vector_deleted 并留待擦除标记。"""
    speaker = FakeSpeaker(delete_ok=False)
    service = VoiceprintService(
        store=store, speaker=speaker, secret=SECRET, idempotency=InMemoryIdempotencyStore()
    )
    repo = PlatformStore()
    app = create_app(
        authorizer=PlatformAuthorizer(repo, voiceprint_ref_secret=SECRET),
        domain_ports={"platform": PlatformPort(repo, voiceprints=service)},
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        token = await device_token(ac)
        await enroll(ac, token)
        result = await ac.request(
            "DELETE",
            f"/api/v1/voiceprints/{ELDER}",
            headers=bearer(token),
            json={"consent": {"method": "voice"}},
        )
    assert result.status_code == 200
    assert result.json()["data"]["vector_deleted"] is False
    assert store.pending_erase() == frozenset({ELDER})


async def test_revoke_without_active_returns_404(client: AsyncClient) -> None:
    token = await device_token(client)
    result = await client.request(
        "DELETE",
        f"/api/v1/voiceprints/{ELDER}",
        headers=bearer(token),
        json={"consent": {"method": "voice"}},
    )
    assert result.status_code == 404
    assert result.json()["error"]["code"] == "VOICEPRINT_NOT_FOUND"


async def test_port_without_service_is_503() -> None:
    """未装声纹服务的实例（纯配置类部署）不能假装有这条能力。"""
    repo = PlatformStore()
    app = create_app(
        authorizer=PlatformAuthorizer(repo), domain_ports={"platform": PlatformPort(repo)}
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        token = await device_token(ac)
        result = await enroll(ac, token)
    assert result.status_code == 503
    assert result.json()["error"]["code"] == "VOICEPRINT_VECTOR_UNAVAILABLE"
