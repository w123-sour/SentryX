"""平台域内存仓储与 Day02 教学种子。

只用 dict，不连数据库；真实仓储在迁移补齐后替换，对外接口保持不变。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from secrets import token_urlsafe
from typing import Any

from companion.contracts.ports import AuthContext


@dataclass
class Session:
    """一条已签发的会话：上下文 + 服务端有效期。"""

    context: AuthContext
    expires_at: datetime


class PlatformStore:
    """平台数据的唯一写入点。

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
        self._seed()

    def _next_id(self, prefix: str) -> str:
        # ★ dict.get(key, 0) 在键不存在时返回默认值，省掉一次 if 判断
        count = self._counters.get(prefix, 0) + 1
        self._counters[prefix] = count
        return f"{prefix}_{count:03d}"

    def _seed(self) -> None:
        """按契约手册第 8 节固定 ID，测试可稳定引用。"""
        self.rooms["room_a"] = {
            "room_id": "room_a",
            "building_id": "building_a",
            "room_label": "1号楼101",
            "bed_count": 1,
            "status": "active",
            "version": 1,
        }
        self.rooms["room_b"] = {
            "room_id": "room_b",
            "building_id": "building_b",
            "room_label": "2号楼201",
            "bed_count": 2,
            "status": "active",
            "version": 1,
        }

        self.elders["elder_demo_a"] = {
            "elder_id": "elder_demo_a",
            "display_name": "王奶奶（教学）",
            "status": "active",
            "version": 1,
        }
        self.elders["elder_demo_b"] = {
            "elder_id": "elder_demo_b",
            "display_name": "李爷爷（教学）",
            "status": "active",
            "version": 1,
        }
        self.elders["elder_demo_c"] = {
            "elder_id": "elder_demo_c",
            "display_name": "张奶奶（教学）",
            "status": "active",
            "version": 1,
        }

        self.devices["pad_demo_01"] = {
            "device_id": "pad_demo_01",
            "label": "单人间平板",
            "status": "active",
            "version": 1,
            "binding": {
                "device_id": "pad_demo_01",
                "room_id": "room_a",
                "bed_no": 1,
                "elder_id": "elder_demo_a",
                "binding_version": 1,
            },
        }
        # ★ 双人间允许 elder_id=null：没锁定个人时只能拿 generic 上下文
        self.devices["pad_demo_02"] = {
            "device_id": "pad_demo_02",
            "label": "双人间平板A",
            "status": "active",
            "version": 1,
            "binding": {
                "device_id": "pad_demo_02",
                "room_id": "room_b",
                "bed_no": 1,
                "elder_id": None,
                "binding_version": 1,
            },
        }
        self.devices["pad_demo_03"] = {
            "device_id": "pad_demo_03",
            "label": "双人间平板B",
            "status": "active",
            "version": 1,
            "binding": None,
        }

        self.personas["persona_demo_01"] = {
            "persona_id": "persona_demo_01",
            "display_name": "孙女",
            "vrm_ref": "vrm/granddaughter.vrm",
            "voice_ref": "voice/female_young.wav",
            "status": "active",
            "version": 1,
        }
        self.personas["persona_demo_02"] = {
            "persona_id": "persona_demo_02",
            "display_name": "老同事",
            "vrm_ref": "vrm/colleague.vrm",
            "voice_ref": "voice/male_old.wav",
            "status": "active",
            "version": 1,
        }

        # ★ 密码只放教学配置，不进日志、Trace 或任何响应 DTO
        self.accounts["staff_demo_a"] = {
            "actor_id": "staff_demo_a",
            "password": "teach-staff-a",
            "role": "staff",
        }
        self.accounts["staff_demo_b"] = {
            "actor_id": "staff_demo_b",
            "password": "teach-staff-b",
            "role": "staff",
        }
        self.accounts["doctor_demo_a"] = {
            "actor_id": "doctor_demo_a",
            "password": "teach-doctor",
            "role": "doctor",
        }
        self.accounts["family_demo_a"] = {
            "actor_id": "family_demo_a",
            "password": "teach-family",
            "role": "family",
        }
        self.accounts["operator_demo_a"] = {
            "actor_id": "operator_demo_a",
            "password": "teach-operator",
            "role": "operator",
        }
        # ★ 对照身份：绑定别家长者，用来验证跨人、跨楼栋一定被拒
        self.accounts["family_demo_b"] = {
            "actor_id": "family_demo_b",
            "password": "teach-family-b",
            "role": "family",
        }

        self.registration["pad_demo_01"] = "reg-pad-01"
        self.registration["pad_demo_02"] = "reg-pad-02"
        self.registration["pad_demo_03"] = "reg-pad-03"

        # ★ 护工用 building_id；医生/家属用 elder_id。两者不能混填
        self.access_bindings["access_staff_a"] = {
            "binding_id": "access_staff_a",
            "actor_id": "staff_demo_a",
            "role": "staff",
            "building_id": "building_a",
            "elder_id": None,
            "status": "active",
            "version": 1,
        }
        self.access_bindings["access_staff_b"] = {
            "binding_id": "access_staff_b",
            "actor_id": "staff_demo_b",
            "role": "staff",
            "building_id": "building_b",
            "elder_id": None,
            "status": "active",
            "version": 1,
        }
        self.access_bindings["access_doctor_a"] = {
            "binding_id": "access_doctor_a",
            "actor_id": "doctor_demo_a",
            "role": "doctor",
            "building_id": None,
            "elder_id": "elder_demo_a",
            "status": "active",
            "version": 1,
        }
        self.access_bindings["access_family_a"] = {
            "binding_id": "access_family_a",
            "actor_id": "family_demo_a",
            "role": "family",
            "building_id": None,
            "elder_id": "elder_demo_a",
            "status": "active",
            "version": 1,
        }
        self.access_bindings["access_family_b"] = {
            "binding_id": "access_family_b",
            "actor_id": "family_demo_b",
            "role": "family",
            "building_id": None,
            "elder_id": "elder_demo_b",
            "status": "active",
            "version": 1,
        }

    def create_session(self, context: AuthContext) -> tuple[str, datetime]:
        """签发会话，返回 (token, expires_at)。"""
        token = token_urlsafe(32)
        # ★ UTC 是瞬时时间的统一口径；业务日期才用 Asia/Shanghai
        expires_at = datetime.now(UTC) + timedelta(hours=1)
        self.sessions[token] = Session(context=context, expires_at=expires_at)
        return token, expires_at

    def get_session(self, token: str) -> Session | None:
        """查会话；过期即删除并返回 None，调用方据此回 401。"""
        session = self.sessions.get(token)
        if session is None:
            return None
        if session.expires_at <= datetime.now(UTC):
            # ★ dict.pop(key, None) 删除并返回值，键不存在也不报错
            self.sessions.pop(token, None)
            return None
        return session

    def current_binding_version(self, device_id: str) -> int | None:
        device = self.devices.get(device_id)
        if device is None or device.get("binding") is None:
            return None
        return device["binding"]["binding_version"]

    def bound_elder(self, device_id: str) -> str | None:
        device = self.devices.get(device_id)
        if device is None or device.get("binding") is None:
            return None
        return device["binding"]["elder_id"]

    def room_candidates(self, device_id: str) -> list[str]:
        """给声纹适配器的房间候选：只列本房间已绑定个人的长者。"""
        candidates: list[str] = []
        device = self.devices.get(device_id)
        if device is None or device.get("binding") is None:
            return candidates
        room_id = device["binding"]["room_id"]
        for other in self.devices.values():
            binding = other.get("binding")
            # ★ and 短路：先判 binding 非空，后面才敢取 binding["room_id"]
            if binding is not None and binding["room_id"] == room_id:
                elder_id = binding["elder_id"]
                if elder_id is not None and elder_id not in candidates:
                    candidates.append(elder_id)
        return candidates

    def building_of_elder(self, elder_id: str) -> str | None:
        """长者所属楼栋从设备绑定反查，不在 Elder DTO 上冗余存。"""
        for device in self.devices.values():
            binding = device.get("binding")
            if binding is not None and binding["elder_id"] == elder_id:
                room = self.rooms.get(binding["room_id"])
                if room is not None:
                    return room["building_id"]
        return None

    def has_access(self, actor_id: str, elder_id: str) -> bool:
        """医生/家属的当前长者绑定；撤销后立即返回 False。"""
        for binding in self.access_bindings.values():
            if (
                binding["actor_id"] == actor_id
                and binding["status"] == "active"
                and binding["elder_id"] == elder_id
            ):
                return True
        return False

    def has_building_access(self, actor_id: str, building_id: str) -> bool:
        """护工的当前楼栋绑定。"""
        for binding in self.access_bindings.values():
            if (
                binding["actor_id"] == actor_id
                and binding["status"] == "active"
                and binding["building_id"] == building_id
            ):
                return True
        return False
