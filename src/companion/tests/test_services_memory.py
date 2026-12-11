"""Day02 G1 红测：SupportGateway 同人偏好读写、空态与 generic 拒绝。"""

import pytest

from companion.contracts.ports import AuthContext

VERIFIED = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    elder_id="elder_demo_a",
    identity_mode="verified",
)
GENERIC = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    identity_mode="generic",
)


async def test_remember_and_recall_preference() -> None:
    """写入 preferred_name 后可召回恰好一条 active；未写入时是空态不是报错。"""
    from companion.services.memory import SupportGateway
    from companion.services.repos import PreferenceRepo
    from companion.tests.test_services_contract import SUPPORT_GATEWAY_SAMPLES

    gateway = SupportGateway(repo=PreferenceRepo())
    # 跨文件对账（空态）：实现返回形状与已冻结样例一致（裸 list []），样例改动即红
    assert (
        await gateway.get_preferences(VERIFIED)
        == SUPPORT_GATEWAY_SAMPLES["preference_empty"]["response"]
    )
    written = await gateway.remember_preference("preferred_name", "王阿姨", "evt_demo_01", VERIFIED)
    assert set(written) == {"elder_id", "key", "value", "status", "source_event_id"}
    assert written["key"] == "preferred_name"
    assert written["value"] == "王阿姨"
    assert written["status"] == "active"
    assert written["source_event_id"] == "evt_demo_01"
    recalled = await gateway.get_preferences(VERIFIED)
    assert recalled == [written]
    # 跨文件对账（普通）：裸 list 五键记录，与样例完全一致
    assert recalled == SUPPORT_GATEWAY_SAMPLES["preference_normal"]["response"]


async def test_generic_mode_cannot_read_preferences() -> None:
    """generic 会话无 elder_id，读写个人偏好都抛 PreferenceDenied(FORBIDDEN)。"""
    from companion.services.memory import PreferenceDenied, SupportGateway
    from companion.services.repos import PreferenceRepo

    gateway = SupportGateway(repo=PreferenceRepo())
    with pytest.raises(PreferenceDenied) as failure:
        await gateway.get_preferences(GENERIC)
    assert failure.value.code == "FORBIDDEN"
    with pytest.raises(PreferenceDenied):
        await gateway.remember_preference("preferred_name", "王阿姨", "evt_demo_01", GENERIC)


# ---------------------------------------------------------------------------
# Day04 红测：偏好四连（Day02 裁决推迟的守护测试，E16 核心）
# ---------------------------------------------------------------------------

# 同 elder 的"新会话"：actor/device 换一套，elder 不变
VERIFIED_NEW_SESSION = AuthContext(
    actor_id="pad_demo_02",
    role="device",
    device_id="pad_demo_02",
    elder_id="elder_demo_a",
    identity_mode="verified",
)
# 另一位长者：绝不允许召回 elder_demo_a 的偏好
OTHER_ELDER = AuthContext(
    actor_id="pad_demo_02",
    role="device",
    device_id="pad_demo_02",
    elder_id="elder_demo_b",
    identity_mode="verified",
)


async def test_correction_supersedes_old_value() -> None:
    """更正 preferred_name：旧条目 superseded、新条目 active，来源与替代关系保留。"""
    from companion.services.memory import SupportGateway
    from companion.services.repos import PreferenceRepo

    repo = PreferenceRepo()
    gateway = SupportGateway(repo=repo)
    first = await gateway.remember_preference("preferred_name", "王阿姨", "evt_demo_01", VERIFIED)
    second = await gateway.remember_preference("preferred_name", "王奶奶", "evt_demo_02", VERIFIED)
    assert first["value"] == "王阿姨" and second["value"] == "王奶奶"
    recalled = await gateway.get_preferences(VERIFIED)
    assert recalled == [second]  # 对外只有新值是 active
    # 对内保留来源与替代链：旧项 superseded 且指向新项，来源都还在
    records = await repo.records()
    old = next(r for r in records if r.source_event_id == "evt_demo_01")
    new = next(r for r in records if r.source_event_id == "evt_demo_02")
    assert old.status == "superseded" and old.superseded_by == new.preference_id
    assert old.source_event_id == "evt_demo_01" and new.source_event_id == "evt_demo_02"


async def test_one_active_per_key() -> None:
    """同 elder+key 第二次写入后，仍只有一条 active（旧的转 superseded 不删除）。"""
    from companion.services.memory import SupportGateway
    from companion.services.repos import PreferenceRepo

    repo = PreferenceRepo()
    gateway = SupportGateway(repo=repo)
    await gateway.remember_preference("favorite_genre", "越剧", "evt_demo_01", VERIFIED)
    await gateway.remember_preference("favorite_genre", "黄梅戏", "evt_demo_02", VERIFIED)
    recalled = await gateway.get_preferences(VERIFIED)
    assert len(recalled) == 1
    assert recalled[0]["value"] == "黄梅戏" and recalled[0]["status"] == "active"
    active = [r for r in await repo.records() if r.key == "favorite_genre" and r.status == "active"]
    assert len(active) == 1


async def test_cross_session_recall_isolated() -> None:
    """同一 elder 新会话能召回；另一 elder 无法召回前者偏好（E16 核心）。"""
    from companion.services.memory import SupportGateway
    from companion.services.repos import PreferenceRepo

    repo = PreferenceRepo()
    gateway = SupportGateway(repo=repo)
    written = await gateway.remember_preference("preferred_name", "王阿姨", "evt_demo_01", VERIFIED)
    # 同 elder 新会话（换 actor/device）召回同值
    assert await gateway.get_preferences(VERIFIED_NEW_SESSION) == [written]
    # 另一位长者召回为空，不是报错也不是串号
    assert await gateway.get_preferences(OTHER_ELDER) == []


async def test_same_source_retry_no_duplicate() -> None:
    """同 source_event_id 重试：幂等返回原记录，不重复插入。"""
    from companion.services.memory import SupportGateway
    from companion.services.repos import PreferenceRepo

    repo = PreferenceRepo()
    gateway = SupportGateway(repo=repo)
    first = await gateway.remember_preference("preferred_name", "王阿姨", "evt_demo_01", VERIFIED)
    retry = await gateway.remember_preference("preferred_name", "王阿姨", "evt_demo_01", VERIFIED)
    assert retry == first
    recalled = await gateway.get_preferences(VERIFIED)
    assert recalled == [first]  # 仍然只有一条
    assert len(await repo.records()) == 1


# ---------------------------------------------------------------------------
# Day06 红测：完整 HTTP 写入偏好后召回 + 内容调用留 Trace
# ---------------------------------------------------------------------------

from httpx import ASGITransport, AsyncClient  # noqa: E402

from companion.main import create_app  # noqa: E402
from companion.services.memory import SupportGateway  # noqa: E402
from companion.services.port import ServicesPort  # noqa: E402
from companion.services.repos import MediaRepo, PreferenceRepo  # noqa: E402
from companion.tests.platform_fakes import memory_platform  # noqa: E402


async def test_recall_after_real_write() -> None:
    """完整 HTTP 写入偏好后，get_preferences 召回同值（同人跨会话）。

    真实 Authorizer（内存平台种子设备 pad_demo_01 → 单人间锁定 elder_demo_a）走完整链路：
    设备登录 → POST 写入 → 重新登录换会话 → GET 召回；直调裸 list 与 HTTP Page 五键双侧对账。
    """
    _, authorizer, platform_port = memory_platform()
    repo = PreferenceRepo()
    app = create_app(
        authorizer=authorizer,
        domain_ports={
            "platform": platform_port,
            "services": ServicesPort(repo=MediaRepo(), preferences=SupportGateway(repo=repo)),
        },
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        first_login = await client.post(
            "/api/v1/auth/device",
            json={"device_id": "pad_demo_01", "registration_token": "reg-pad-01"},
        )
        assert first_login.status_code == 200, first_login.text
        headers = {"Authorization": f"Bearer {first_login.json()['data']['access_token']}"}
        written = await client.post(
            "/api/v1/elders/elder_demo_a/preferences",
            headers=headers,
            json={
                "key": "preferred_name",
                "value": "王阿姨",
                "source_event_id": "evt_demo_01",
            },
        )
        assert written.status_code == 200, written.text
        record = written.json()["data"]
        assert set(record) == {"elder_id", "key", "value", "status", "source_event_id"}
        # 同人跨会话：重新登录换会话再召回同值
        second_login = await client.post(
            "/api/v1/auth/device",
            json={"device_id": "pad_demo_01", "registration_token": "reg-pad-01"},
        )
        assert second_login.status_code == 200, second_login.text
        recalled = await client.get(
            "/api/v1/elders/elder_demo_a/preferences",
            headers={"Authorization": f"Bearer {second_login.json()['data']['access_token']}"},
        )
        assert recalled.status_code == 200, recalled.text
        assert recalled.json()["data"]["items"] == [record]
    # 双侧对账（守则2）：直调裸 list 与 HTTP Page 内层五键逐字一致，任一侧漂移即红
    direct = await SupportGateway(repo=repo).get_preferences(
        AuthContext(
            actor_id="pad_demo_01",
            role="device",
            device_id="pad_demo_01",
            elder_id="elder_demo_a",
            identity_mode="verified",
        )
    )
    assert direct == [record]


async def test_content_call_carries_trace() -> None:
    """任一媒体调用响应 trace_id 与 X-Trace-Id 头一致（内容调用留 Trace）。"""
    _, authorizer, platform_port = memory_platform()
    app = create_app(
        authorizer=authorizer,
        domain_ports={
            "platform": platform_port,
            "services": ServicesPort(repo=MediaRepo()),
        },
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        login = await client.post(
            "/api/v1/auth/device",
            json={"device_id": "pad_demo_01", "registration_token": "reg-pad-01"},
        )
        assert login.status_code == 200, login.text
        response = await client.get(
            "/api/v1/media/search",
            headers={"Authorization": f"Bearer {login.json()['data']['access_token']}"},
        )
    assert response.status_code == 200, response.text
    assert response.json()["trace_id"] == response.headers["X-Trace-Id"]
