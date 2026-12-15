"""声纹向量 Redis 持久化（B 方案）回归：键空间/TTL/覆盖写/擦除/fail-closed。

裁决（2026-12-15）：向量从"进程内存 72h"改为 Redis 持久化（AOF），
TTL 365 天镜像平台 voiceprints.expires_at，revoke→DEL 才是失效入口；
Redis 不可用：enroll/delete 503、match null 降级通用模式。
"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from companion.platform.voiceprint_api import DEFAULT_TTL
from companion.voice.speaker import derive_voiceprint_ref

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "voiceprint_service.py"
PCM = b"\x01\x00" * 24000
HEADERS = {"Authorization": "Bearer dev-token"}
REF = derive_voiceprint_ref("secret", "elder_a")
CANDIDATE = {"token": "cnd_" + "1" * 24, "voiceprint_ref": REF}


def _load_service() -> ModuleType:
    existing = sys.modules.get("voiceprint_service")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("voiceprint_service", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["voiceprint_service"] = module
    spec.loader.exec_module(module)
    return module


class FakeRedis:
    """记录 SET/MGET/DEL 调用的假 Redis；down=True 时模拟连接故障。"""

    def __init__(self, *, down: bool = False) -> None:
        self.data: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.down = down

    def _check(self) -> None:
        if self.down:
            raise RedisConnectionError("fake redis down")

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self._check()
        self.data[key] = value
        if ex is not None:
            self.ttls[key] = ex

    async def mget(self, keys: list[str]) -> list[str | None]:
        self._check()
        return [self.data.get(key) for key in keys]

    async def delete(self, key: str) -> int:
        self._check()
        return 1 if self.data.pop(key, None) is not None else 0


def _store(service: ModuleType, fake: FakeRedis) -> Any:
    return service.RedisVectorStore(fake)


async def test_put_uses_ref_namespace_and_mirror_ttl() -> None:
    service = _load_service()
    fake = FakeRedis()
    store = _store(service, fake)
    await store.put(REF, [0.1] * service.DIM)
    key = "vpr:" + REF
    assert key in fake.data  # 键只含 ref，不含 elder_id/姓名
    assert "elder" not in key
    assert json.loads(fake.data[key]) == pytest.approx([0.1] * service.DIM)
    # TTL 镜像平台 365 天：长期有效，revoke 才是失效入口
    assert fake.ttls[key] == int(DEFAULT_TTL.total_seconds())
    assert int(DEFAULT_TTL.total_seconds()) == service.DEFAULT_TTL_S


async def test_best_mget_cosine_and_overwrite() -> None:
    service = _load_service()
    fake = FakeRedis()
    store = _store(service, fake)
    await store.put(REF, [1.0, 0.0])
    best = await store.best([1.0, 0.0], [service.Candidate(**CANDIDATE)])
    assert best == (CANDIDATE["token"], pytest.approx(1.0))
    # 同 ref 覆盖写（重注册语义）
    await store.put(REF, [0.0, 1.0])
    best = await store.best([1.0, 0.0], [service.Candidate(**CANDIDATE)])
    assert best == (CANDIDATE["token"], pytest.approx(0.0))
    # 缺失候选跳过；全缺失回 None
    other = service.Candidate(token="cnd_" + "2" * 24, voiceprint_ref="vpr_" + "f" * 24)
    assert await store.best([1.0, 0.0], [other]) is None


async def test_delete_and_prune_noop() -> None:
    service = _load_service()
    fake = FakeRedis()
    store = _store(service, fake)
    await store.put(REF, [1.0])
    await store.prune()  # Redis EX 原生过期，prune 不动数据
    assert "vpr:" + REF in fake.data
    assert await store.delete(REF) is True
    assert await store.delete(REF) is False


async def test_service_fail_closed_when_redis_down() -> None:
    service = _load_service()
    app = service.create_app("dev-token", store=_store(service, FakeRedis(down=True)))
    transport = httpx.ASGITransport(app=app)
    body = {"pcm_b64": base64.b64encode(PCM).decode("ascii"), "voiceprint_ref": REF}
    async with httpx.AsyncClient(transport=transport, base_url="http://vpr") as client:
        enrolled = await client.post("/internal/speaker/enroll", json=body, headers=HEADERS)
        assert enrolled.status_code == 503
        assert enrolled.json()["detail"] == "VOICEPRINT_STORE_UNAVAILABLE"
        matched = await client.post(
            "/internal/speaker/match",
            json={"pcm_b64": body["pcm_b64"], "candidates": [CANDIDATE]},
            headers=HEADERS,
        )
        assert matched.status_code == 200
        assert matched.json() is None  # 降级通用模式，不硬猜
        deleted = await client.delete(f"/internal/speaker/{REF}", headers=HEADERS)
        assert deleted.status_code == 503  # 擦除失败必须报错，留 vector_delete_pending 补删


async def test_service_round_trip_via_redis_store() -> None:
    service = _load_service()
    fake = FakeRedis()
    app = service.create_app("dev-token", store=_store(service, fake))
    transport = httpx.ASGITransport(app=app)
    body = {"pcm_b64": base64.b64encode(PCM).decode("ascii"), "voiceprint_ref": REF}
    async with httpx.AsyncClient(transport=transport, base_url="http://vpr") as client:
        assert (await client.get("/health")).json() == {"status": "ok"}
        enrolled = await client.post("/internal/speaker/enroll", json=body, headers=HEADERS)
        assert enrolled.status_code == 200
        matched = await client.post(
            "/internal/speaker/match",
            json={"pcm_b64": body["pcm_b64"], "candidates": [CANDIDATE]},
            headers=HEADERS,
        )
        assert matched.json()["similarity"] >= 0.99
        # 模拟服务重启：新建 app 复用同一 Redis（向量仍在）
        app2 = service.create_app("dev-token", store=_store(service, fake))
        transport2 = httpx.ASGITransport(app=app2)
        async with httpx.AsyncClient(transport=transport2, base_url="http://vpr") as client2:
            again = await client2.post(
                "/internal/speaker/match",
                json={"pcm_b64": body["pcm_b64"], "candidates": [CANDIDATE]},
                headers=HEADERS,
            )
            assert again.json()["similarity"] >= 0.99
        deleted = await client.delete(f"/internal/speaker/{REF}", headers=HEADERS)
        assert deleted.json() == {"deleted": True}
        assert "vpr:" + REF not in fake.data
