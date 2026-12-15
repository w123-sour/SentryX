"""平台域内存仓储：PlatformRepository 的进程内实现。

只用 dict，不连数据库；供 CI、快速调试与双夹具回归的 memory 侧使用。
业务规则（CAS、床位容量、重复授权）与 SqlPlatformRepository 同合同落地。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from typing import Any

from companion.contracts.ports import AuthContext
from companion.platform import seed
from companion.platform.http import ContractError
from companion.platform.repository import ID_FIELD, Session

LOG = logging.getLogger(__name__)

# occupancy 只在仓储内部用于声纹候选；对外 DTO 由 contracts/platform 的 Room 定义，不含该字段
_ROOM_INTERNAL_KEYS = frozenset({"occupant_ids"})
# persona_id 只在仓储内部用于人设绑定；对外只经 /auth/me 的 persona 快照暴露
_ELDER_INTERNAL_KEYS = frozenset({"persona_id"})


def _public_room(room: dict[str, Any]) -> dict[str, Any]:
    """剥掉房间的内部字段，保持与真库 _room_dict 同形。"""
    return {key: value for key, value in room.items() if key not in _ROOM_INTERNAL_KEYS}


def _public_elder(elder: dict[str, Any]) -> dict[str, Any]:
    """剥掉长者的内部绑定字段，保持与真库 _elder_dict 同形。"""
    return {key: value for key, value in elder.items() if key not in _ELDER_INTERNAL_KEYS}


def _public_entity(kind: str, entity: dict[str, Any]) -> dict[str, Any]:
    if kind == "rooms":
        return _public_room(entity)
    if kind == "elders":
        return _public_elder(entity)
    return dict(entity)


class PlatformStore:
    """平台数据的唯一写入点（内存实现）。

    成员 1 独占。其它域只能通过 Authorizer / DomainPort 间接使用，不直接 import 本类。
    """

    def __init__(self) -> None:
        self.elders: dict[str, dict[str, Any]] = {}
        self.rooms: dict[str, dict[str, Any]] = {}
        self.devices: dict[str, dict[str, Any]] = {}
        self.personas: dict[str, dict[str, Any]] = {}
        self.access_bindings: dict[str, dict[str, Any]] = {}
        self.accounts: dict[str, dict[str, Any]] = {}
        self.registration: dict[str, str] = {}
        self.sessions: dict[str, Session] = {}
        self._counters: dict[str, int] = {}
        seed.fill_memory(self)

    def _next_id(self, prefix: str) -> str:
        # ★ dict.get(key, 0) 在键不存在时返回默认值，省掉一次 if 判断
        count = self._counters.get(prefix, 0) + 1
        self._counters[prefix] = count
        return f"{prefix}_{count:03d}"

    def _collection(self, kind: str) -> dict[str, dict[str, Any]]:
        return getattr(self, kind)

    async def verify_password(self, username: str, password: str) -> dict[str, Any] | None:
        account = self.accounts.get(username)
        if account is None or account["password"] != password:
            return None
        return {"actor_id": account["actor_id"], "role": account["role"]}

    async def get_registration(self, device_id: str) -> str | None:
        return self.registration.get(device_id)

    async def upsert_registration(self, device_id: str, token: str) -> bool:
        # 设备必须先登记，凭证不能凭空挂到一个不存在的 device_id 上
        if device_id not in self.devices:
            return False
        self.registration[device_id] = token
        return True

    async def create_session(self, context: AuthContext) -> tuple[str, datetime]:
        """签发会话，返回 (token, expires_at)。"""
        token = token_urlsafe(32)
        # ★ UTC 是瞬时时间的统一口径；业务日期才用 Asia/Shanghai
        expires_at = datetime.now(UTC) + timedelta(hours=1)
        self.sessions[token] = Session(context=context, expires_at=expires_at)
        return token, expires_at

    async def get_session(self, token: str) -> Session | None:
        """查会话；过期即删除并返回 None，调用方据此回 401。"""
        session = self.sessions.get(token)
        if session is None:
            return None
        if session.expires_at <= datetime.now(UTC):
            # ★ dict.pop(key, None) 删除并返回值，键不存在也不报错
            self.sessions.pop(token, None)
            return None
        return session

    async def delete_session(self, token: str) -> None:
        self.sessions.pop(token, None)

    async def replace_session_context(self, token: str, context: AuthContext) -> bool:
        session = self.sessions.get(token)
        if session is None:
            return False
        session.context = context
        return True

    async def get_device(self, device_id: str) -> dict[str, Any] | None:
        device = self.devices.get(device_id)
        return dict(device) if device is not None else None

    async def get_room(self, room_id: str) -> dict[str, Any] | None:
        room = self.rooms.get(room_id)
        return _public_room(room) if room is not None else None

    async def list_entities(self, kind: str) -> list[dict[str, Any]]:
        items = [dict(item) for item in self._collection(kind).values()]
        return [_public_entity(kind, item) for item in items]

    async def get_entity(self, kind: str, entity_id: str) -> dict[str, Any] | None:
        entity = self._collection(kind).get(entity_id)
        if entity is None:
            return None
        return _public_entity(kind, entity)

    async def create_entity(self, kind: str, prefix: str, entity: dict[str, Any]) -> dict[str, Any]:
        new_id = self._next_id(prefix)
        stored = dict(entity)
        stored[ID_FIELD[kind]] = new_id
        stored["version"] = 1
        self._collection(kind)[new_id] = stored
        return _public_entity(kind, stored)

    async def update_entity(
        self, kind: str, entity_id: str, changes: dict[str, Any], expected_version: int
    ) -> dict[str, Any]:
        collection = self._collection(kind)
        entity = collection.get(entity_id)
        if entity is None:
            raise ContractError(404, "NOT_FOUND", "资源不存在。")
        if expected_version != entity["version"]:
            raise ContractError(409, "VERSION_CONFLICT", "资源已被他人修改，请刷新后重试。")
        if kind == "rooms":
            new_bed_count = changes.get("bed_count", entity["bed_count"])
            for device in self.devices.values():
                binding = device.get("binding")
                if binding is None or binding["room_id"] != entity_id:
                    continue
                if binding["bed_no"] > new_bed_count:
                    raise ContractError(409, "STATE_CONFLICT", "减小容量会影响现有床位占用。")
        entity.update(changes)
        entity["version"] += 1
        return _public_entity(kind, entity)

    async def bind_device(
        self,
        device_id: str,
        room_id: str,
        bed_no: int,
        elder_id: str | None,
        expected_version: int,
    ) -> dict[str, Any]:
        device = self.devices.get(device_id)
        if device is None:
            raise ContractError(404, "NOT_FOUND", "设备不存在。")
        if expected_version != device["version"]:
            raise ContractError(409, "VERSION_CONFLICT", "设备信息已变更，请刷新后重试。")
        room = self.rooms.get(room_id)
        if room is None or room["status"] != "active":
            raise ContractError(404, "NOT_FOUND", "房间不存在或已停用。")
        if bed_no > room["bed_count"]:
            raise ContractError(409, "STATE_CONFLICT", "床位号超出房间容量。")
        if elder_id is not None and elder_id not in self.elders:
            raise ContractError(404, "NOT_FOUND", "长者档案不存在。")
        # ★ 同一房间同一床位只能被一台设备占用；换绑时排除设备自己
        for other in self.devices.values():
            binding = other.get("binding")
            if other["device_id"] == device_id or binding is None:
                continue
            if binding["room_id"] == room_id and binding["bed_no"] == bed_no:
                raise ContractError(409, "STATE_CONFLICT", "该床位已被其它设备占用。")
        previous = device.get("binding")
        # ★ 换绑递增 binding_version；旧会话的 authenticate 会据此拒绝
        version = (previous["binding_version"] + 1) if previous is not None else 1
        binding = {
            "device_id": device_id,
            "room_id": room_id,
            "bed_no": bed_no,
            "elder_id": elder_id,
            "binding_version": version,
        }
        device["binding"] = binding
        device["version"] += 1
        return dict(binding)

    async def create_access_binding(self, entity: dict[str, Any]) -> dict[str, Any]:
        for binding in self.access_bindings.values():
            if (
                binding["status"] == "active"
                and binding["actor_id"] == entity["actor_id"]
                and binding["role"] == entity["role"]
                and binding["building_id"] == entity["building_id"]
                and binding["elder_id"] == entity["elder_id"]
            ):
                raise ContractError(409, "STATE_CONFLICT", "重复的有效授权关系。")
        new_id = self._next_id("access")
        stored = dict(entity)
        stored["binding_id"] = new_id
        stored["status"] = "active"
        stored["version"] = 1
        self.access_bindings[new_id] = stored
        return dict(stored)

    async def revoke_access_binding(self, binding_id: str) -> dict[str, Any]:
        binding = self.access_bindings.get(binding_id)
        if binding is None:
            raise ContractError(404, "NOT_FOUND", "授权关系不存在。")
        binding["status"] = "revoked"
        binding["version"] += 1
        # ★ 撤销即时生效：has_access / has_building_access 每次都读这个状态
        return dict(binding)

    async def current_binding_version(self, device_id: str) -> int | None:
        device = self.devices.get(device_id)
        if device is None or device.get("binding") is None:
            return None
        return device["binding"]["binding_version"]

    async def get_active_binding_for(self, actor_id: str) -> dict[str, Any] | None:
        """actor 当前有效的授权关系（登录时注入 elder_id / building_id 用）。"""
        for binding in self.access_bindings.values():
            if binding["actor_id"] == actor_id and binding["status"] == "active":
                return dict(binding)
        return None

    async def bound_elder(self, device_id: str) -> str | None:
        device = self.devices.get(device_id)
        if device is None or device.get("binding") is None:
            return None
        return device["binding"]["elder_id"]

    async def room_candidates(self, device_id: str) -> list[str]:
        """给声纹适配器的房间候选：房间住客 + 同房间已绑定个人的长者，去重保序。"""
        candidates: list[str] = []
        device = self.devices.get(device_id)
        if device is None or device.get("binding") is None:
            return candidates
        room_id = device["binding"]["room_id"]
        room = self.rooms.get(room_id) or {}
        for elder_id in room.get("occupant_ids") or []:
            if elder_id and elder_id not in candidates:
                candidates.append(elder_id)
        for other in self.devices.values():
            binding = other.get("binding")
            # ★ and 短路：先判 binding 非空，后面才敢取 binding["room_id"]
            if binding is not None and binding["room_id"] == room_id:
                elder_id = binding["elder_id"]
                if elder_id is not None and elder_id not in candidates:
                    candidates.append(elder_id)
        return candidates

    async def building_of_elder(self, elder_id: str) -> str | None:
        """长者所属楼栋从设备绑定反查；与真库同口径：只认 active，多台返回 None。"""
        buildings: list[str] = []
        for device in self.devices.values():
            if device["status"] != "active":
                continue
            binding = device.get("binding")
            if binding is None or binding["elder_id"] != elder_id:
                continue
            room = self.rooms.get(binding["room_id"])
            if room is not None:
                buildings.append(room["building_id"])
        if len(buildings) > 1:
            # ★ 只记数量不记 elder_id：日志不出现长者标识
            LOG.warning("elder has multiple active devices; building resolution skipped")
            return None
        return buildings[0] if buildings else None

    async def persona_of_elder(self, elder_id: str) -> dict[str, Any] | None:
        """长者绑定的生效人设；与真库同合同：未绑定/停用一律 None。"""
        elder = self.elders.get(elder_id)
        if elder is None:
            return None
        persona_id = elder.get("persona_id")
        if not persona_id:
            return None
        persona = self.personas.get(persona_id)
        if persona is None or persona.get("status") != "active":
            return None
        return dict(persona)

    async def device_of_elder(self, elder_id: str) -> str | None:
        """长者当前可派单的平板；与真库同口径：只认 active，多台返回 None。"""
        matched = [
            device["device_id"]
            for device in self.devices.values()
            if device["status"] == "active"
            and device.get("binding") is not None
            and device["binding"]["elder_id"] == elder_id
        ]
        if len(matched) > 1:
            LOG.warning("elder has multiple active devices; reminder dispatch skipped")
            return None
        return matched[0] if matched else None

    async def building_of_room(self, room_id: str) -> str | None:
        """房间所属楼栋；与真库实现同口径，房间不存在返回 None。"""
        room = self.rooms.get(room_id)
        return room["building_id"] if room is not None else None

    async def has_access(self, actor_id: str, elder_id: str) -> bool:
        """医生/家属的当前长者绑定；撤销后立即返回 False。"""
        for binding in self.access_bindings.values():
            if (
                binding["actor_id"] == actor_id
                and binding["status"] == "active"
                and binding["elder_id"] == elder_id
            ):
                return True
        return False

    async def has_building_access(self, actor_id: str, building_id: str) -> bool:
        """护工的当前楼栋绑定。"""
        for binding in self.access_bindings.values():
            if (
                binding["actor_id"] == actor_id
                and binding["status"] == "active"
                and binding["building_id"] == building_id
            ):
                return True
        return False
