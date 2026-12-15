"""平台域业务端口：把 18 个 operation 分派到 PlatformRepository。

只做数据操作与过滤/分页；权限判定在 http.py（角色/资源）与 authorizer.py（当前关系）。
CAS、床位容量、重复授权等数据完整性规则在仓储实现内（内存/真库同合同）。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, cast

from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError
from companion.platform.repository import ID_FIELD, PlatformRepository
from companion.platform.voiceprint_api import VoiceprintService

logger = logging.getLogger(__name__)


class PlatformPort:
    """实现 contracts.ports.DomainPort 协议。"""

    def __init__(
        self,
        repo: PlatformRepository,
        on_binding_revoked: Callable[[str], Awaitable[None]] | None = None,
        voiceprints: VoiceprintService | None = None,
    ) -> None:
        self._repo = repo
        # E13：设备换绑/撤销时立即关闭其语音通道的回调（main 注入 SpeechRuntime.close_device）
        self._on_binding_revoked = on_binding_revoked
        # 声纹注册/撤销的编排层；未注入（纯配置类测试）时两个端点回 503
        self._voiceprints = voiceprints

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        # ★ 列表
        if operation == "list_elders":
            return await self._list("elders", arguments["filters"])
        if operation == "list_rooms":
            return await self._list("rooms", arguments["filters"])
        if operation == "list_devices":
            return await self._list("devices", arguments["filters"])
        if operation == "list_personas":
            return await self._list("personas", arguments["filters"])
        if operation == "list_access_bindings":
            return await self._list("access_bindings", arguments["filters"])

        # ★ 创建
        if operation == "create_elder":
            return await self._create("elders", "elder", arguments["body"])
        if operation == "create_room":
            return await self._create("rooms", "room", arguments["body"])
        if operation == "create_device":
            return await self._create("devices", "device", arguments["body"])
        if operation == "create_persona":
            return await self._create("personas", "persona", arguments["body"])
        if operation == "create_access_binding":
            return await self._repo.create_access_binding(cast(Any, arguments["body"]).model_dump())

        # ★ 修改（带 expected_version 的 compare-and-set，事务在仓储内）
        if operation == "update_elder":
            return await self._update("elders", arguments["elder_id"], arguments["body"])
        if operation == "update_room":
            return await self._update("rooms", arguments["room_id"], arguments["body"])
        if operation == "update_device":
            return await self._update("devices", arguments["device_id"], arguments["body"])
        if operation == "update_persona":
            return await self._update("personas", arguments["persona_id"], arguments["body"])

        # ★ 读取 / 绑定 / 撤销 / 指标
        if operation == "get_elder":
            return await self._get("elders", arguments["elder_id"])
        if operation == "bind_device":
            body = cast(Any, arguments["body"])
            device_id = cast(str, arguments["device_id"])
            result = await self._repo.bind_device(
                device_id,
                body.room_id,
                body.bed_no,
                body.elder_id,
                body.expected_version,
            )
            # E13：换绑递增 binding_version，旧语音通道立即关闭（不等下次 offer 懒关闭）
            # 撤销回调属于业务提交后的副作用，失败只能记日志，绝不能回滚已完成的绑定或让请求 500
            if self._on_binding_revoked is not None:
                try:
                    await self._on_binding_revoked(device_id)
                except Exception:
                    logger.exception(
                        "E13 撤销回调执行失败（绑定已提交，不影响本次结果）: device=%s",
                        device_id,
                    )
            return result
        if operation == "reset_device_credential":
            body = cast(Any, arguments["body"])
            ok = await self._repo.upsert_registration(
                cast(str, arguments["device_id"]), body.registration_token
            )
            if not ok:
                raise ContractError(404, "NOT_FOUND", "设备不存在。")
            return {"device_id": arguments["device_id"], "reset": True}
        if operation == "revoke_access_binding":
            return await self._repo.revoke_access_binding(cast(str, arguments["binding_id"]))
        if operation == "enroll_voiceprint":
            body = cast(Any, arguments["body"])
            return await self._voiceprint_service().enroll(
                actor=actor,
                elder_id=body.elder_id,
                pcm_b64=body.pcm_b64,
                sample_ms=body.sample_ms,
                method=body.consent.method,
                note=body.consent.note,
                idempotency_key=cast(str, arguments["idempotency_key"]),
            )
        if operation == "revoke_voiceprint":
            body = cast(Any, arguments["body"])
            return await self._voiceprint_service().revoke(
                actor=actor,
                elder_id=cast(str, arguments["elder_id"]),
                method=body.consent.method,
                note=body.consent.note,
            )
        if operation == "metrics":
            return "sentryx_platform_ready=1\n"

        raise ContractError(400, "UNKNOWN_OPERATION", "未实现的平台操作。")

    def _voiceprint_service(self) -> VoiceprintService:
        if self._voiceprints is None:
            raise ContractError(
                503, "VOICEPRINT_VECTOR_UNAVAILABLE", "声纹功能未装配，本实例不提供声纹接口。"
            )
        return self._voiceprints

    async def _list(self, name: str, filters: Any) -> dict[str, object]:
        items = await self._repo.list_entities(name)

        # ★ status 为 None 表示不过滤；显式传 inactive 才筛
        status = getattr(filters, "status", None)
        if status is not None:
            items = [item for item in items if item["status"] == status]
        building_id = getattr(filters, "building_id", None)
        if building_id is not None:
            items = [item for item in items if item["building_id"] == building_id]
        actor_id = getattr(filters, "actor_id", None)
        if actor_id is not None:
            items = [item for item in items if item["actor_id"] == actor_id]
        role = getattr(filters, "role", None)
        if role is not None:
            items = [item for item in items if item["role"] == role]

        # ★ 先按授权/过滤再计数；配置列表按 ID 升序
        key = ID_FIELD[name]
        items.sort(key=lambda item: item[key])
        total = len(items)
        offset = filters.offset
        limit = filters.limit
        return {
            "items": items[offset : offset + limit],
            "limit": limit,
            "offset": offset,
            "total": total,
        }

    async def _create(self, name: str, prefix: str, body: Any) -> dict[str, Any]:
        # ★ model_dump() 把 Pydantic 模型转成普通 dict，便于存入仓储
        return await self._repo.create_entity(name, prefix, body.model_dump())

    async def _get(self, name: str, entity_id: object) -> dict[str, Any]:
        entity = await self._repo.get_entity(name, cast(str, entity_id))
        if entity is None:
            # ★ 授权已通过才走到这里，所以 404 不会泄露未授权对象的存在性
            raise ContractError(404, "NOT_FOUND", "资源不存在。")
        return entity

    async def _update(self, name: str, entity_id: object, body: Any) -> dict[str, Any]:
        # ★ exclude_unset 只取调用方真正传了的字段；Patch 模型已禁止显式 null
        changes = body.model_dump(exclude_unset=True, exclude={"expected_version"})
        return await self._repo.update_entity(
            name, cast(str, entity_id), changes, body.expected_version
        )
