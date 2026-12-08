"""平台域业务端口：把 18 个 operation 分派到内存仓储。

只做数据操作；权限判定在 http.py（角色/资源）与 authorizer.py（当前关系）完成。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

from typing import Any, cast

from companion.contracts.ports import AuthContext
from companion.platform.http import ContractError
from companion.platform.store import PlatformStore

# ★ 每个集合对应一种实体的 ID 字段名，分页排序按它升序
_ID_FIELD = {
    "elders": "elder_id",
    "rooms": "room_id",
    "devices": "device_id",
    "personas": "persona_id",
    "access_bindings": "binding_id",
}


class PlatformPort:
    """实现 contracts.ports.DomainPort 协议。"""

    def __init__(self, store: PlatformStore) -> None:
        self._store = store

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        # ★ 列表
        if operation == "list_elders":
            return self._list("elders", arguments["filters"])
        if operation == "list_rooms":
            return self._list("rooms", arguments["filters"])
        if operation == "list_devices":
            return self._list("devices", arguments["filters"])
        if operation == "list_personas":
            return self._list("personas", arguments["filters"])
        if operation == "list_access_bindings":
            return self._list("access_bindings", arguments["filters"])

        # ★ 创建
        if operation == "create_elder":
            return self._create("elders", "elder", arguments["body"])
        if operation == "create_room":
            return self._create("rooms", "room", arguments["body"])
        if operation == "create_device":
            return self._create("devices", "device", arguments["body"])
        if operation == "create_persona":
            return self._create("personas", "persona", arguments["body"])
        if operation == "create_access_binding":
            return self._create_access_binding(arguments["body"])

        # ★ 修改（带 expected_version 的 compare-and-set）
        if operation == "update_elder":
            return self._update("elders", arguments["elder_id"], arguments["body"])
        if operation == "update_room":
            return self._update("rooms", arguments["room_id"], arguments["body"])
        if operation == "update_device":
            return self._update("devices", arguments["device_id"], arguments["body"])
        if operation == "update_persona":
            return self._update("personas", arguments["persona_id"], arguments["body"])

        # ★ 读取 / 绑定 / 撤销 / 指标
        if operation == "get_elder":
            return self._get("elders", arguments["elder_id"])
        if operation == "bind_device":
            return self._bind_device(arguments["device_id"], arguments["body"])
        if operation == "revoke_access_binding":
            return self._revoke(arguments["binding_id"])
        if operation == "metrics":
            return "sentryx_platform_ready=1\n"

        raise ContractError(400, "UNKNOWN_OPERATION", "未实现的平台操作。")

    def _collection(self, name: str) -> dict[str, dict[str, Any]]:
        # ★ dict 属性值相同引用：拿到仓储里的字典，改动会直接落到仓储
        return getattr(self._store, name)

    def _list(self, name: str, filters: Any) -> dict[str, object]:
        items = list(self._collection(name).values())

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
        key = _ID_FIELD[name]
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

    def _create(self, name: str, prefix: str, body: Any) -> dict[str, Any]:
        collection = self._collection(name)
        new_id = self._store._next_id(prefix)
        # ★ model_dump() 把 Pydantic 模型转成普通 dict，便于存入仓储
        entity = body.model_dump()
        entity[_ID_FIELD[name]] = new_id
        entity["version"] = 1
        collection[new_id] = entity
        return dict(entity)

    def _get(self, name: str, entity_id: object) -> dict[str, Any]:
        entity = self._collection(name).get(cast(str, entity_id))
        if entity is None:
            # ★ 授权已通过才走到这里，所以 404 不会泄露未授权对象的存在性
            raise ContractError(404, "NOT_FOUND", "资源不存在。")
        return dict(entity)

    def _update(self, name: str, entity_id: object, body: Any) -> dict[str, Any]:
        collection = self._collection(name)
        entity = collection.get(cast(str, entity_id))
        if entity is None:
            raise ContractError(404, "NOT_FOUND", "资源不存在。")
        if body.expected_version != entity["version"]:
            raise ContractError(409, "VERSION_CONFLICT", "资源已被他人修改，请刷新后重试。")

        # ★ exclude_unset 只取调用方真正传了的字段；Patch 模型已禁止显式 null
        changes = body.model_dump(exclude_unset=True, exclude={"expected_version"})
        if name == "rooms":
            new_bed_count = changes.get("bed_count", entity["bed_count"])
            for device in self._store.devices.values():
                binding = device.get("binding")
                if binding is None or binding["room_id"] != entity_id:
                    continue
                if binding["bed_no"] > new_bed_count:
                    raise ContractError(409, "STATE_CONFLICT", "减小容量会影响现有床位占用。")

        entity.update(changes)
        entity["version"] += 1
        return dict(entity)

    def _bind_device(self, device_id: object, body: Any) -> dict[str, Any]:
        device = self._store.devices.get(cast(str, device_id))
        if device is None:
            raise ContractError(404, "NOT_FOUND", "设备不存在。")
        if body.expected_version != device["version"]:
            raise ContractError(409, "VERSION_CONFLICT", "设备信息已变更，请刷新后重试。")
        room = self._store.rooms.get(body.room_id)
        if room is None or room["status"] != "active":
            raise ContractError(404, "NOT_FOUND", "房间不存在或已停用。")
        if body.bed_no > room["bed_count"]:
            raise ContractError(409, "STATE_CONFLICT", "床位号超出房间容量。")
        if body.elder_id is not None and body.elder_id not in self._store.elders:
            raise ContractError(404, "NOT_FOUND", "长者档案不存在。")

        # ★ 同一房间同一床位只能被一台设备占用；换绑时排除设备自己
        for other in self._store.devices.values():
            binding = other.get("binding")
            if other["device_id"] == device_id or binding is None:
                continue
            if binding["room_id"] == body.room_id and binding["bed_no"] == body.bed_no:
                raise ContractError(409, "STATE_CONFLICT", "该床位已被其它设备占用。")

        previous = device.get("binding")
        # ★ 换绑递增 binding_version；旧会话的 authenticate 会据此拒绝
        version = (previous["binding_version"] + 1) if previous is not None else 1
        binding = {
            "device_id": device_id,
            "room_id": body.room_id,
            "bed_no": body.bed_no,
            "elder_id": body.elder_id,
            "binding_version": version,
        }
        device["binding"] = binding
        device["version"] += 1
        return dict(binding)

    def _create_access_binding(self, body: Any) -> dict[str, Any]:
        for binding in self._store.access_bindings.values():
            if (
                binding["status"] == "active"
                and binding["actor_id"] == body.actor_id
                and binding["role"] == body.role
                and binding["building_id"] == body.building_id
                and binding["elder_id"] == body.elder_id
            ):
                raise ContractError(409, "STATE_CONFLICT", "重复的有效授权关系。")
        new_id = self._store._next_id("access")
        entity = body.model_dump()
        entity["binding_id"] = new_id
        entity["status"] = "active"
        entity["version"] = 1
        self._store.access_bindings[new_id] = entity
        return dict(entity)

    def _revoke(self, binding_id: object) -> dict[str, Any]:
        binding = self._store.access_bindings.get(cast(str, binding_id))
        if binding is None:
            raise ContractError(404, "NOT_FOUND", "授权关系不存在。")
        binding["status"] = "revoked"
        binding["version"] += 1
        # ★ 撤销即时生效：has_access / has_building_access 每次都读这个状态
        return dict(binding)
