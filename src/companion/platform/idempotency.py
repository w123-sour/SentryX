"""平台域幂等回执：`Idempotency-Key` → 上一次响应快照。

语义（与 care 域保持一致，但表分开）：

- 同一 `(operation, actor_id, key)` + 同一 `request_hash` → **回放原响应**，不再执行；
- 同一 key 但 `request_hash` 不同 → `409 IDEMPOTENCY_CONFLICT`，不做"先到先得"式的覆盖；
- 并发同 key 插入撞唯一键 → 也按 409 处理，让调用方带同一个 key 重试（此时能命中回放）。

内存实现只给测试与 `platform_store=memory` 用；真库走 `SqlIdempotencyStore`。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Protocol, cast

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.domain.models import PlatformIdempotencyReceipt
from companion.platform.http import ContractError

_CONFLICT = "同一 Idempotency-Key 对应的请求内容不一致。"


def request_hash(payload: dict[str, Any]) -> str:
    """规范化后取 SHA-256：键序、空格变体不影响去重判定。"""
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _check(previous_hash: str, current_hash: str) -> None:
    if previous_hash != current_hash:
        raise ContractError(409, "IDEMPOTENCY_CONFLICT", _CONFLICT)


class IdempotencyStore(Protocol):
    async def replay(
        self, operation: str, actor_id: str, key: str, payload_hash: str
    ) -> dict[str, Any] | None: ...

    async def remember(
        self, operation: str, actor_id: str, key: str, payload_hash: str, response: dict[str, Any]
    ) -> None: ...


class InMemoryIdempotencyStore:
    """单进程实现：重启即忘记，只保证一次请求内的重放正确性。"""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str, str], tuple[str, dict[str, Any]]] = {}

    async def replay(
        self, operation: str, actor_id: str, key: str, payload_hash: str
    ) -> dict[str, Any] | None:
        row = self._rows.get((operation, actor_id, key))
        if row is None:
            return None
        previous_hash, response = row
        _check(previous_hash, payload_hash)
        return response

    async def remember(
        self, operation: str, actor_id: str, key: str, payload_hash: str, response: dict[str, Any]
    ) -> None:
        self._rows[(operation, actor_id, key)] = (payload_hash, response)


class SqlIdempotencyStore:
    """真库实现：回执持久化，跨进程/重启仍可回放。"""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    @asynccontextmanager
    async def _tx(self) -> AsyncIterator[AsyncSession]:
        try:
            async with self._factory() as session, session.begin():
                yield session
        except (OperationalError, InterfaceError, OSError) as error:
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "平台数据库暂不可用。") from error

    async def replay(
        self, operation: str, actor_id: str, key: str, payload_hash: str
    ) -> dict[str, Any] | None:
        async with self._tx() as session:
            row = (
                await session.execute(
                    select(PlatformIdempotencyReceipt).where(
                        PlatformIdempotencyReceipt.operation == operation,
                        PlatformIdempotencyReceipt.actor_id == actor_id,
                        PlatformIdempotencyReceipt.idempotency_key == key,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            _check(row.request_hash, payload_hash)
            return cast(dict[str, Any], row.response)

    async def remember(
        self, operation: str, actor_id: str, key: str, payload_hash: str, response: dict[str, Any]
    ) -> None:
        try:
            async with self._tx() as session:
                session.add(
                    PlatformIdempotencyReceipt(
                        operation=operation,
                        actor_id=actor_id,
                        idempotency_key=key,
                        request_hash=payload_hash,
                        response=response,
                    )
                )
        except IntegrityError as error:
            # 并发同 key：后到者不覆盖，让调用方用同一 key 重试去命中回放
            raise ContractError(409, "IDEMPOTENCY_CONFLICT", _CONFLICT) from error
