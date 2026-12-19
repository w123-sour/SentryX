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


# ---------------------------------------------------------------------------
# 长期记忆仓储红测段（2026-12-13）：MemoryStore 合同——追加写入、按人召回、
# 余弦检索 top-N、类别过滤、跨人硬隔离、1024 维红线。
# 记录形状封闭五字段（embedding 不进记录）；向量维度用本段字面量 1024 双侧守卫，
# 实现常量漂移即红（守则3）。
# ---------------------------------------------------------------------------

from dataclasses import asdict  # noqa: E402

from companion.services.repos import MemoryRepo  # noqa: E402

MEMORY_DIM = 1024


def _vec(head: list[float]) -> list[float]:
    """1024 维测试向量：头部给定、尾部补零，构造确定的余弦序。"""
    return head + [0.0] * (MEMORY_DIM - len(head))


# 余弦序固定：cos(E1,E1)=1.0 > cos(E1,E2)=0.8 > cos(E1,E3)=0.0
E1 = _vec([1.0])
E2 = _vec([0.8, 0.6])
E3 = _vec([0.0, 1.0])


async def test_memory_add_list_roundtrip() -> None:
    """add → list_all 召回同一记录；形状封闭五字段，按 (created_at, chunk_id) 升序。"""
    repo = MemoryRepo()
    first = await repo.add(
        "elder_demo_a", "王阿姨喜欢越剧《红楼梦》选段", category="preference", embedding=E1
    )
    second = await repo.add(
        "elder_demo_a", "李爷爷喜欢《地道战》", category="history", embedding=E3
    )
    assert set(asdict(first)) == {"chunk_id", "elder_id", "content", "category", "created_at"}
    assert first.elder_id == "elder_demo_a" and first.content == "王阿姨喜欢越剧《红楼梦》选段"
    # 同瞬写入 tie-break 按 chunk_id，相对顺序不冻结 → 集合对账；时间序在真库段确定性覆盖
    assert set(await repo.list_all("elder_demo_a")) == {first, second}
    assert await repo.list_all("elder_demo_a", category="history") == [second]


async def test_memory_search_ranks_by_cosine() -> None:
    """余弦检索按相似度降序 top-N；embedding 为空的行不参与检索。"""
    repo = MemoryRepo()
    top = await repo.add("elder_demo_a", "喜欢越剧", embedding=E1)
    mid = await repo.add("elder_demo_a", "喜欢黄梅戏", embedding=E2)
    low = await repo.add("elder_demo_a", "喜欢散步", embedding=E3)
    await repo.add("elder_demo_a", "未向量化记忆")  # embedding=None 不参与检索
    assert await repo.search("elder_demo_a", E1) == [top, mid, low]
    assert await repo.search("elder_demo_a", E1, limit=2) == [top, mid]


async def test_memory_category_filter() -> None:
    """category 过滤：检索与召回都只命中同类目。"""
    repo = MemoryRepo()
    pref = await repo.add("elder_demo_a", "喜欢越剧", category="preference", embedding=E1)
    health = await repo.add("elder_demo_a", "血压正常", category="health", embedding=E1)
    assert await repo.search("elder_demo_a", E1, category="preference") == [pref]
    assert await repo.list_all("elder_demo_a", category="health") == [health]


async def test_memory_cross_elder_isolated() -> None:
    """另一位长者的记忆互不串号：召回与检索都必须为空（闸门二红线）。"""
    repo = MemoryRepo()
    mine = await repo.add("elder_demo_a", "喜欢越剧", embedding=E1)
    assert await repo.list_all("elder_demo_b") == []
    assert await repo.search("elder_demo_b", E1) == []
    assert await repo.list_all("elder_demo_a") == [mine]


async def test_memory_embedding_dim_enforced() -> None:
    """1024 维红线：写入/检索向量维度不符一律 ValueError；embedding 可空合法。"""
    repo = MemoryRepo()
    with pytest.raises(ValueError):
        await repo.add("elder_demo_a", "坏向量", embedding=[0.0] * 3)
    nullable = await repo.add("elder_demo_a", "无向量合法", embedding=None)
    assert nullable.chunk_id
    with pytest.raises(ValueError):
        await repo.search("elder_demo_a", [0.0] * 3)


# ---------------------------------------------------------------------------
# 装配红测段（2026-12-13，缺口2）：build_services_port 记忆仓储随库形态自动切换——
# 无 session_factory → 内存版 MemoryRepo；有 → SqlMemoryRepo；显式 memory 参数优先。
# 仿 SupportGateway 偏好仓储口径（自动切换，无需手动选择），行为同契约。
# ---------------------------------------------------------------------------

from companion.config import get_settings  # noqa: E402
from companion.infra.db import create_engine, create_session_factory  # noqa: E402
from companion.services.defaults import build_services_port  # noqa: E402
from companion.services.repos import SqlMemoryRepo  # noqa: E402


def test_build_port_defaults_to_memory_repo() -> None:
    """无 session_factory（演示/无库模式）：装配内存版 MemoryRepo。"""
    port = build_services_port(get_settings())
    assert isinstance(port._memory, MemoryRepo)


async def test_build_port_switches_to_sql_repo_with_factory() -> None:
    """传 session_factory：装配 SqlMemoryRepo（memory_chunks 真库仓储）。"""
    engine = create_engine(get_settings())
    try:
        port = build_services_port(get_settings(), session_factory=create_session_factory(engine))
        assert isinstance(port._memory, SqlMemoryRepo)
    finally:
        await engine.dispose()


def test_build_port_explicit_memory_wins() -> None:
    """显式传入 memory 优先于自动切换（测试注入/替换走同一参数）。"""
    provided = MemoryRepo()
    port = build_services_port(get_settings(), memory=provided)
    assert port._memory is provided


# ---------------------------------------------------------------------------
# 记忆 operation 红测段（2026-12-13，缺口1 本域）：ServicesPort
# add_memory / search_memory 分发 + HTTP 面。红线：跨人二次校验（E20）、
# generic 拒绝、1024 维转 422、未装配 503。
# HTTP 授权用例走真实 Authorizer 全链路（2026-12-14 裁决清单③收口，挂起期
# FakeAuth 授权缝已删）：device 本人读写、跨人 403、generic 403、
# operator/staff/family/医生 403——裁决 A 严格模式（family 即使 verified
# 且带绑定 elder_id 也不得穿透，正是该裁决拒绝「照抄偏好」的核心关切）。
# ---------------------------------------------------------------------------

from typing import cast  # noqa: E402

from companion.platform.http import ContractError  # noqa: E402
from companion.services.api import Memory, MemorySearch, MemoryWrite  # noqa: E402


async def test_port_add_and_search_memory() -> None:
    """add_memory 五键形状；search_memory 余弦降序 top-N，无向量条目不参与。"""
    port = ServicesPort(repo=MediaRepo(), memory=MemoryRepo())
    top = cast(
        Memory,
        await port.execute(
            "add_memory",
            VERIFIED,
            {
                "elder_id": "elder_demo_a",
                "body": MemoryWrite(content="喜欢越剧", category="preference", embedding=E1),
            },
        ),
    )
    mid = cast(
        Memory,
        await port.execute(
            "add_memory",
            VERIFIED,
            {
                "elder_id": "elder_demo_a",
                "body": MemoryWrite(content="喜欢黄梅戏", category="preference", embedding=E2),
            },
        ),
    )
    low = cast(
        Memory,
        await port.execute(
            "add_memory",
            VERIFIED,
            {
                "elder_id": "elder_demo_a",
                "body": MemoryWrite(content="喜欢散步", category="health", embedding=E3),
            },
        ),
    )
    await port.execute(
        "add_memory",
        VERIFIED,
        {"elder_id": "elder_demo_a", "body": MemoryWrite(content="未向量化记忆")},
    )
    assert set(top.model_dump()) == {"chunk_id", "elder_id", "content", "category", "created_at"}
    assert top.elder_id == "elder_demo_a" and top.content == "喜欢越剧"
    found = cast(
        list[Memory],
        await port.execute(
            "search_memory",
            VERIFIED,
            {"elder_id": "elder_demo_a", "body": MemorySearch(embedding=E1)},
        ),
    )
    assert [item.chunk_id for item in found] == [top.chunk_id, mid.chunk_id, low.chunk_id]
    limited = cast(
        list[Memory],
        await port.execute(
            "search_memory",
            VERIFIED,
            {"elder_id": "elder_demo_a", "body": MemorySearch(embedding=E1, limit=2)},
        ),
    )
    assert [item.chunk_id for item in limited] == [top.chunk_id, mid.chunk_id]


async def test_port_memory_generic_rejected() -> None:
    """generic 会话无 elder_id：读写记忆一律 403 FORBIDDEN（与偏好同语义）。"""
    port = ServicesPort(repo=MediaRepo(), memory=MemoryRepo())
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "add_memory",
            GENERIC,
            {"elder_id": "elder_demo_a", "body": MemoryWrite(content="x")},
        )
    assert failure.value.status_code == 403 and failure.value.code == "FORBIDDEN"
    with pytest.raises(ContractError):
        await port.execute(
            "search_memory",
            GENERIC,
            {"elder_id": "elder_demo_a", "body": MemorySearch(embedding=E1)},
        )


async def test_port_memory_cross_person_rejected() -> None:
    """路径 elder_id 与服务端绑定不一致：业务层二次校验 403（E20 教训）。"""
    port = ServicesPort(repo=MediaRepo(), memory=MemoryRepo())
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "add_memory",
            VERIFIED,
            {"elder_id": "elder_demo_b", "body": MemoryWrite(content="x")},
        )
    assert failure.value.status_code == 403 and failure.value.code == "FORBIDDEN"
    with pytest.raises(ContractError):
        await port.execute(
            "search_memory",
            VERIFIED,
            {"elder_id": "elder_demo_b", "body": MemorySearch(embedding=E1)},
        )


async def test_port_memory_bad_dim_rejected() -> None:
    """维度红线在边界转 422 VALIDATION_ERROR：1024 维不符不落库。"""
    port = ServicesPort(repo=MediaRepo(), memory=MemoryRepo())
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "add_memory",
            VERIFIED,
            {"elder_id": "elder_demo_a", "body": MemoryWrite(content="x", embedding=[0.0] * 3)},
        )
    assert failure.value.status_code == 422 and failure.value.code == "VALIDATION_ERROR"
    with pytest.raises(ContractError):
        await port.execute(
            "search_memory",
            VERIFIED,
            {"elder_id": "elder_demo_a", "body": MemorySearch(embedding=[0.0] * 3)},
        )


async def test_port_memory_unavailable_without_store() -> None:
    """未装配 MemoryStore：503 DEPENDENCY_UNAVAILABLE（fail-closed，不冒充可用）。"""
    port = ServicesPort(repo=MediaRepo())
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "add_memory",
            VERIFIED,
            {"elder_id": "elder_demo_a", "body": MemoryWrite(content="x")},
        )
    assert failure.value.status_code == 503 and failure.value.code == "DEPENDENCY_UNAVAILABLE"


async def test_http_memory_device_owner_write_then_search() -> None:
    """真实 Authorizer 全链路·device 本人（verified）：写入→检索 200，五键形状、trace 对齐。"""
    _, authorizer, platform_port = memory_platform()
    app = create_app(
        authorizer=authorizer,
        domain_ports={
            "platform": platform_port,
            "services": ServicesPort(repo=MediaRepo(), memory=MemoryRepo()),
        },
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        login = await client.post(
            "/api/v1/auth/device",
            json={"device_id": "pad_demo_01", "registration_token": "reg-pad-01"},
        )
        assert login.status_code == 200, login.text
        headers = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
        written = await client.post(
            "/api/v1/elders/elder_demo_a/memories",
            headers=headers,
            json={
                "content": "王阿姨喜欢越剧《红楼梦》选段",
                "category": "preference",
                "embedding": E1,
            },
        )
        assert written.status_code == 200, written.text
        record = written.json()["data"]
        assert set(record) == {"chunk_id", "elder_id", "content", "category", "created_at"}
        found = await client.post(
            "/api/v1/elders/elder_demo_a/memories/search",
            headers=headers,
            json={"embedding": E1, "limit": 5},
        )
        assert found.status_code == 200, found.text
        assert [item["chunk_id"] for item in found.json()["data"]] == [record["chunk_id"]]
        assert found.json()["trace_id"] == found.headers["X-Trace-Id"]


async def test_http_memory_cross_person_403() -> None:
    """真实 Authorizer 全链路·跨人：pad_demo_01（elder_demo_a）请求 elder_demo_b → 403。"""
    _, authorizer, platform_port = memory_platform()
    app = create_app(
        authorizer=authorizer,
        domain_ports={
            "platform": platform_port,
            "services": ServicesPort(repo=MediaRepo(), memory=MemoryRepo()),
        },
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        login = await client.post(
            "/api/v1/auth/device",
            json={"device_id": "pad_demo_01", "registration_token": "reg-pad-01"},
        )
        assert login.status_code == 200, login.text
        response = await client.post(
            "/api/v1/elders/elder_demo_b/memories",
            headers={"Authorization": f"Bearer {login.json()['data']['access_token']}"},
            json={"content": "别人家的记忆", "embedding": E1},
        )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_http_memory_generic_device_403() -> None:
    """真实 Authorizer 全链路·generic：pad_demo_02（双人间未锁定）→ 403（裁决 A 要求 verified）。"""
    _, authorizer, platform_port = memory_platform()
    app = create_app(
        authorizer=authorizer,
        domain_ports={
            "platform": platform_port,
            "services": ServicesPort(repo=MediaRepo(), memory=MemoryRepo()),
        },
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        login = await client.post(
            "/api/v1/auth/device",
            json={"device_id": "pad_demo_02", "registration_token": "reg-pad-02"},
        )
        assert login.status_code == 200, login.text
        response = await client.post(
            "/api/v1/elders/elder_demo_a/memories",
            headers={"Authorization": f"Bearer {login.json()['data']['access_token']}"},
            json={"content": "generic 越权写入", "embedding": E1},
        )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "FORBIDDEN"


async def test_http_memory_personnel_roles_403() -> None:
    """真实 Authorizer 全链路·人员角色：operator/staff/family/医生一律 403（裁决 A）。

    family 用 /auth/me 取自己绑定的 elder_id 发起请求——verified + 绑定 elder_id
    的家属同样不得穿透，正是裁决拒绝「照抄偏好」的核心关切。
    """
    _, authorizer, platform_port = memory_platform()
    app = create_app(
        authorizer=authorizer,
        domain_ports={
            "platform": platform_port,
            "services": ServicesPort(repo=MediaRepo(), memory=MemoryRepo()),
        },
    )
    accounts = [
        ("operator_demo_a", "teach-operator"),
        ("staff_demo_a", "teach-staff-a"),
        ("family_demo_a", "teach-family"),
        ("doctor_demo_a", "teach-doctor"),
    ]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        for username, password in accounts:
            login = await client.post(
                "/api/v1/auth/login", json={"username": username, "password": password}
            )
            assert login.status_code == 200, f"{username} 登录失败：{login.text}"
            headers = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
            target = "elder_demo_a"
            if username == "family_demo_a":
                me = await client.get("/api/v1/auth/me", headers=headers)
                assert me.status_code == 200, me.text
                target = me.json()["data"]["elder_id"] or "elder_demo_a"
            response = await client.post(
                f"/api/v1/elders/{target}/memories",
                headers=headers,
                json={"content": "越权写入", "embedding": E1},
            )
            assert response.status_code == 403, f"{username} 应被拒绝：{response.text}"
            assert response.json()["error"]["code"] == "FORBIDDEN"


# ---------------------------------------------------------------------------
# embedding 红测段（2026-12-14，Day07 adapter 档位）：EmbeddingAdapter 双实现
# + port 自动记/文本检索。口径：mock=SHAKE-256 确定性向量（仅测试/演示，
# 真实语义检索须 real 档位）；real=OpenAI 兼容云端 API（transport 可注入，
# 进程内不起模型——硬规则1）；add_memory 未带向量时自动 embed content；
# search 的 query/embedding 二选一（都给/都不给 422）。
# 1024 维用本段字面量双侧守卫（守则3）。
# ---------------------------------------------------------------------------

import json  # noqa: E402

import httpx  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from companion.infra.adapters.base import EmbeddingAdapter  # noqa: E402
from companion.infra.adapters.embedding import (  # noqa: E402
    EmbeddingError,
    MockEmbeddingAdapter,
    OpenAICompatibleEmbeddingAdapter,
)


class _FailingEmbeddings(EmbeddingAdapter):
    """上游不可用的捕获型假实现：验证 embed 失败转 503，不吞错。"""

    async def embed(self, text: str) -> list[float]:
        raise EmbeddingError("upstream down")


async def test_mock_embedding_deterministic_shape() -> None:
    """mock 向量：1024 维、单位范数、同文本同向量、异文本异向量（确定性）。"""
    adapter = MockEmbeddingAdapter()
    first = await adapter.embed("王阿姨喜欢越剧")
    again = await adapter.embed("王阿姨喜欢越剧")
    other = await adapter.embed("李爷爷喜欢散步")
    assert len(first) == 1024
    assert sum(v * v for v in first) == pytest.approx(1.0, abs=1e-6)
    assert first == again
    assert first != other


async def test_openai_compatible_embedding_request_shape() -> None:
    """real 档位：POST {base}/embeddings 携带 model+input，解析 data[0].embedding。"""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2]}]})

    adapter = OpenAICompatibleEmbeddingAdapter(
        base_url="https://embed.example.com/v1",
        api_key="sk-test",
        model="test-embedding",
        timeout_ms=5000,
        transport=httpx.MockTransport(handler),
    )
    vector = await adapter.embed("喜欢越剧")
    assert vector == [0.1, 0.2]
    assert seen[0].url.path.endswith("/embeddings")
    assert json.loads(seen[0].content) == {"model": "test-embedding", "input": ["喜欢越剧"]}
    assert seen[0].headers["Authorization"] == "Bearer sk-test"


async def test_openai_compatible_embedding_dimensions_sent_when_configured() -> None:
    """dimensions 配置后随请求携带（服务端截断对齐 1024 红线）；非正值构造即拒。

    背景：doubao-embedding-vision 原生 2048 维，实测方舟 OpenAI 兼容接口支持
    dimensions 截断到 1024（2026-12-18）；未配置时 body 不携带该键（上方
    请求形状用例的全等断言守护）。
    """
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"embedding": [0.1]}]})

    adapter = OpenAICompatibleEmbeddingAdapter(
        base_url="https://embed.example.com/v1",
        api_key="sk-test",
        model="test-embedding",
        timeout_ms=5000,
        dimensions=1024,
        transport=httpx.MockTransport(handler),
    )
    await adapter.embed("喜欢越剧")
    assert json.loads(seen[0].content)["dimensions"] == 1024
    with pytest.raises(ValueError):
        OpenAICompatibleEmbeddingAdapter(
            base_url="https://embed.example.com/v1",
            api_key="",
            model="m",
            dimensions=0,
        )


def test_get_embedding_adapter_passes_dimensions_from_settings() -> None:
    """装配缝守卫：Settings.embedding_dimension（.env EMBEDDING_DIMENSION）透传给 adapter。"""
    from companion.config import Settings  # 局部导入不受分段守则限制
    from companion.infra.adapters import get_embedding_adapter

    adapter = get_embedding_adapter(
        Settings(
            embedding_adapter="real",
            embedding_base_url="https://embed.example.com/v1",
            embedding_model="m",
            embedding_dimension=1024,
        )
    )
    assert isinstance(adapter, OpenAICompatibleEmbeddingAdapter)
    assert adapter._dimensions == 1024


async def test_openai_compatible_embedding_failure() -> None:
    """real 档位：HTTP 错误与坏响应形状都抛 EmbeddingError，不吞错不假造向量。"""
    failing = OpenAICompatibleEmbeddingAdapter(
        base_url="https://embed.example.com/v1",
        api_key="",
        model="m",
        timeout_ms=5000,
        transport=httpx.MockTransport(lambda _request: httpx.Response(500, json={"error": "boom"})),
    )
    with pytest.raises(EmbeddingError):
        await failing.embed("x")
    broken = OpenAICompatibleEmbeddingAdapter(
        base_url="https://embed.example.com/v1",
        api_key="",
        model="m",
        timeout_ms=5000,
        transport=httpx.MockTransport(lambda _request: httpx.Response(200, json={"data": []})),
    )
    with pytest.raises(EmbeddingError):
        await broken.embed("x")


async def test_port_add_memory_auto_embeds() -> None:
    """自动记：add_memory 未带向量时服务端经 adapter embed content，检索可命中。"""
    port = ServicesPort(repo=MediaRepo(), memory=MemoryRepo(), embeddings=MockEmbeddingAdapter())
    written = cast(
        Memory,
        await port.execute(
            "add_memory",
            VERIFIED,
            {
                "elder_id": "elder_demo_a",
                "body": MemoryWrite(content="王阿姨喜欢越剧《红楼梦》选段"),
            },
        ),
    )
    found = cast(
        list[Memory],
        await port.execute(
            "search_memory",
            VERIFIED,
            {
                "elder_id": "elder_demo_a",
                "body": MemorySearch(query="王阿姨喜欢越剧《红楼梦》选段"),
            },
        ),
    )
    assert [item.chunk_id for item in found] == [written.chunk_id]


async def test_port_search_by_query_text() -> None:
    """文本检索（自动回忆）：query 命中 top-1，与显式向量路径结果一致（旧口径不回归）。"""
    adapter = MockEmbeddingAdapter()
    port = ServicesPort(repo=MediaRepo(), memory=MemoryRepo(), embeddings=adapter)
    top = cast(
        Memory,
        await port.execute(
            "add_memory",
            VERIFIED,
            {"elder_id": "elder_demo_a", "body": MemoryWrite(content="喜欢越剧", embedding=E1)},
        ),
    )
    await port.execute(
        "add_memory",
        VERIFIED,
        {"elder_id": "elder_demo_a", "body": MemoryWrite(content="喜欢散步", embedding=E3)},
    )
    by_query = cast(
        list[Memory],
        await port.execute(
            "search_memory",
            VERIFIED,
            {"elder_id": "elder_demo_a", "body": MemorySearch(query="喜欢越剧")},
        ),
    )
    assert next(item.chunk_id for item in by_query) == top.chunk_id
    by_vector = cast(
        list[Memory],
        await port.execute(
            "search_memory",
            VERIFIED,
            {
                "elder_id": "elder_demo_a",
                "body": MemorySearch(embedding=await adapter.embed("喜欢越剧")),
            },
        ),
    )
    assert by_vector == by_query


def test_memory_search_requires_query_or_embedding() -> None:
    """二选一红线：query 与 embedding 都给或都不给，DTO 层直接拒绝（HTTP 层 422）。"""
    with pytest.raises(ValidationError):
        MemorySearch(query="x", embedding=E1)
    with pytest.raises(ValidationError):
        MemorySearch()


async def test_port_search_query_without_adapter_503() -> None:
    """query 检索但 embedding 服务未接入：503 DEPENDENCY_UNAVAILABLE，不冒充可用。"""
    port = ServicesPort(repo=MediaRepo(), memory=MemoryRepo())
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "search_memory",
            VERIFIED,
            {"elder_id": "elder_demo_a", "body": MemorySearch(query="喜欢越剧")},
        )
    assert failure.value.status_code == 503 and failure.value.code == "DEPENDENCY_UNAVAILABLE"


async def test_port_auto_embed_failure_503() -> None:
    """自动记时上游 embedding 失败：转 503 不吞错、不落假向量。"""
    port = ServicesPort(repo=MediaRepo(), memory=MemoryRepo(), embeddings=_FailingEmbeddings())
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "add_memory",
            VERIFIED,
            {"elder_id": "elder_demo_a", "body": MemoryWrite(content="x")},
        )
    assert failure.value.status_code == 503 and failure.value.code == "DEPENDENCY_UNAVAILABLE"
