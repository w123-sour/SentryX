"""偏好与长期记忆消费面：只经 ServicesPort.execute 直调，不碰对端表。

授权由 services 域两道闸门负责；本层再做一次 verified 身份短路：
generic / 跨人请求不发起任何调用（权限矩阵 6.2：通用模式不带个人记忆）。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Protocol, cast
from uuid import uuid4

from companion.contracts.models import Page
from companion.contracts.ports import AuthContext, DomainPort
from companion.dialogue.tools import ToolError
from companion.platform.api import Listing
from companion.platform.http import ContractError
from companion.services.api import (
    Memory,
    MemorySearch,
    MemoryWrite,
    Preference,
    PreferenceWrite,
)


class PreferenceGateway(Protocol):
    """低敏偏好直调合同：本人有效项读取与更正写入。"""

    async def list_active(self, actor: AuthContext) -> list[Preference]: ...

    async def remember(
        self, actor: AuthContext, *, key: str, value: str, source_event_id: str
    ) -> Preference: ...


class MemoryGateway(Protocol):
    """长期记忆直调合同：写入时服务端自动生成向量，检索可直接给文本 query。"""

    async def add(
        self, actor: AuthContext, content: str, *, category: str | None = None
    ) -> Memory: ...

    async def search(
        self, actor: AuthContext, query: str, *, limit: int = 5, category: str | None = None
    ) -> list[Memory]: ...


def _bound_elder(actor: AuthContext) -> str:
    """身份只认服务端授权上下文；generic 或无 elder_id 一律短路。"""
    if actor.identity_mode != "verified" or actor.elder_id is None:
        raise ToolError("FORBIDDEN", "当前身份不能读写个人偏好或记忆。")
    return actor.elder_id


def _tool_error(error: ContractError) -> ToolError:
    return ToolError(error.code, str(error.detail))


class ServicesSupportGateway:
    """四个工具共用一个适配器：偏好 + 长期记忆全部走 ServicesPort 直调合同。"""

    def __init__(self, port: DomainPort) -> None:
        self._port = port

    async def list_active(self, actor: AuthContext) -> list[Preference]:
        elder_id = _bound_elder(actor)
        try:
            page = await self._port.execute(
                "get_preferences",
                actor,
                {"elder_id": elder_id, "filters": Listing(limit=100, offset=0)},
            )
        except ContractError as error:
            raise _tool_error(error) from None
        if not isinstance(page, Page):
            raise ToolError("DEPENDENCY_UNAVAILABLE", "偏好服务返回了无法识别的结果。")
        items = cast("Page[Preference]", page).items
        return [item for item in items if item.status == "active"]

    async def remember(
        self, actor: AuthContext, *, key: str, value: str, source_event_id: str
    ) -> Preference:
        elder_id = _bound_elder(actor)
        try:
            record = await self._port.execute(
                "remember_preference",
                actor,
                {
                    "elder_id": elder_id,
                    "body": PreferenceWrite(key=key, value=value, source_event_id=source_event_id),
                },
            )
        except ContractError as error:
            raise _tool_error(error) from None
        if not isinstance(record, Preference):
            raise ToolError("DEPENDENCY_UNAVAILABLE", "偏好服务返回了无法识别的结果。")
        return record

    async def add(self, actor: AuthContext, content: str, *, category: str | None = None) -> Memory:
        elder_id = _bound_elder(actor)
        try:
            record = await self._port.execute(
                "add_memory",
                actor,
                {
                    "elder_id": elder_id,
                    "body": MemoryWrite(content=content, category=category),
                },
            )
        except ContractError as error:
            raise _tool_error(error) from None
        if not isinstance(record, Memory):
            raise ToolError("DEPENDENCY_UNAVAILABLE", "记忆服务返回了无法识别的结果。")
        return record

    async def search(
        self, actor: AuthContext, query: str, *, limit: int = 5, category: str | None = None
    ) -> list[Memory]:
        elder_id = _bound_elder(actor)
        try:
            records = await self._port.execute(
                "search_memory",
                actor,
                {
                    "elder_id": elder_id,
                    "body": MemorySearch(query=query, limit=limit, category=category),
                },
            )
        except ContractError as error:
            raise _tool_error(error) from None
        if not isinstance(records, list):
            raise ToolError("DEPENDENCY_UNAVAILABLE", "记忆服务返回了无法识别的结果。")
        return [cast(Memory, record) for record in records]


class InMemorySupportGateway:
    """无 services 注入时的演示/测试实现：同合同、进程内、确定性子串检索。"""

    def __init__(self) -> None:
        self._preferences: dict[tuple[str, str], Preference] = {}
        self._memories: list[Memory] = []

    async def list_active(self, actor: AuthContext) -> list[Preference]:
        elder_id = _bound_elder(actor)
        return [
            record
            for (owner, _), record in self._preferences.items()
            if owner == elder_id and record.status == "active"
        ]

    async def remember(
        self, actor: AuthContext, *, key: str, value: str, source_event_id: str
    ) -> Preference:
        elder_id = _bound_elder(actor)
        record = Preference(
            elder_id=elder_id,
            key=key,
            value=value,
            status="active",
            source_event_id=source_event_id,
        )
        self._preferences[(elder_id, key)] = record
        return record

    async def add(self, actor: AuthContext, content: str, *, category: str | None = None) -> Memory:
        elder_id = _bound_elder(actor)
        record = Memory(
            chunk_id=f"chunk_{uuid4().hex}",
            elder_id=elder_id,
            content=content,
            category=category,
            created_at=datetime.now(UTC),
        )
        self._memories.append(record)
        return record

    async def search(
        self, actor: AuthContext, query: str, *, limit: int = 5, category: str | None = None
    ) -> list[Memory]:
        elder_id = _bound_elder(actor)
        scoped = [
            record
            for record in self._memories
            if record.elder_id == elder_id and (category is None or record.category == category)
        ]
        matched = [record for record in scoped if query and query in record.content]
        # 演示档没有真实向量：query 未命中时按最近写入返回，避免"永远想不起来"
        return (matched or scoped)[-limit:]
