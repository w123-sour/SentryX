"""Day02 教学种子：固定 ID，内存与真库共用同一份数据。

密码只作教学配置：内存版明文比对（进程内），真库版 PBKDF2 哈希落库；
两者都不进日志、Trace 或任何响应 DTO。PR-2 的 seed_teaching.py 复用 seed_sql。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.domain.models import (
    AccessBinding,
    Device,
    DeviceBinding,
    DeviceRegistration,
    Elder,
    Persona,
    PlatformAccount,
    Room,
)

ROOMS: list[dict[str, Any]] = [
    {
        "room_id": "room_a",
        "building_id": "building_a",
        "room_label": "1号楼101",
        "bed_count": 1,
        # ★ 住客列表是声纹候选的来源：单人间一名住客，登录即锁定本人
        "occupant_ids": ["elder_demo_a"],
        "status": "active",
        "version": 1,
    },
    {
        "room_id": "room_b",
        "building_id": "building_b",
        "room_label": "2号楼201",
        "bed_count": 2,
        # ★ 双人间两名住客：设备登录只能拿 generic，等声纹在两人中比对后才提升
        "occupant_ids": ["elder_demo_b", "elder_demo_c"],
        "status": "active",
        "version": 1,
    },
]

ELDERS: list[dict[str, Any]] = [
    {
        "elder_id": "elder_demo_a",
        "display_name": "王奶奶（教学）",
        "status": "active",
        "version": 1,
        # ★ 陪伴人设绑定：/auth/me 据此附带 persona，平板切换数字人形象
        "persona_id": "persona_demo_01",
    },
    {
        "elder_id": "elder_demo_b",
        "display_name": "李爷爷（教学）",
        "status": "active",
        "version": 1,
        "persona_id": "persona_demo_02",
    },
    {
        "elder_id": "elder_demo_c",
        "display_name": "张奶奶（教学）",
        "status": "active",
        "version": 1,
        # ★ 双人间第二位长者也有人设：认领/声纹认出她时同样换形象（孙女→宵宫）
        "persona_id": "persona_demo_01",
    },
]

# ★ 双人间允许 elder_id=null：没锁定个人时只能拿 generic 上下文；pad_demo_03 无绑定
DEVICES: list[dict[str, Any]] = [
    {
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
    },
    {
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
    },
    {
        "device_id": "pad_demo_03",
        "label": "双人间平板B",
        "status": "active",
        "version": 1,
        "binding": None,
    },
]

PERSONAS: list[dict[str, Any]] = [
    {
        "persona_id": "persona_demo_01",
        "display_name": "孙女",
        "vrm_ref": "vrm/granddaughter.vrm",
        "voice_ref": "voice/female_young.wav",
        "status": "active",
        "version": 1,
    },
    {
        "persona_id": "persona_demo_02",
        "display_name": "老同事",
        "vrm_ref": "vrm/colleague.vrm",
        "voice_ref": "voice/male_old.wav",
        "status": "active",
        "version": 1,
    },
]

ACCOUNTS: dict[str, dict[str, str]] = {
    "staff_demo_a": {"actor_id": "staff_demo_a", "password": "teach-staff-a", "role": "staff"},
    "staff_demo_b": {"actor_id": "staff_demo_b", "password": "teach-staff-b", "role": "staff"},
    "doctor_demo_a": {"actor_id": "doctor_demo_a", "password": "teach-doctor", "role": "doctor"},
    "family_demo_a": {"actor_id": "family_demo_a", "password": "teach-family", "role": "family"},
    "operator_demo_a": {
        "actor_id": "operator_demo_a",
        "password": "teach-operator",
        "role": "operator",
    },
    # ★ 对照身份：绑定别家长者，用来验证跨人、跨楼栋一定被拒
    "family_demo_b": {"actor_id": "family_demo_b", "password": "teach-family-b", "role": "family"},
}

REGISTRATIONS: dict[str, str] = {
    "pad_demo_01": "reg-pad-01",
    "pad_demo_02": "reg-pad-02",
    "pad_demo_03": "reg-pad-03",
}

# ★ 护工用 building_id；医生/家属用 elder_id。两者不能混填
ACCESS_BINDINGS: list[dict[str, Any]] = [
    {
        "binding_id": "access_staff_a",
        "actor_id": "staff_demo_a",
        "role": "staff",
        "building_id": "building_a",
        "elder_id": None,
        "status": "active",
        "version": 1,
    },
    {
        "binding_id": "access_staff_b",
        "actor_id": "staff_demo_b",
        "role": "staff",
        "building_id": "building_b",
        "elder_id": None,
        "status": "active",
        "version": 1,
    },
    {
        "binding_id": "access_doctor_a",
        "actor_id": "doctor_demo_a",
        "role": "doctor",
        "building_id": None,
        "elder_id": "elder_demo_a",
        "status": "active",
        "version": 1,
    },
    {
        "binding_id": "access_family_a",
        "actor_id": "family_demo_a",
        "role": "family",
        "building_id": None,
        "elder_id": "elder_demo_a",
        "status": "active",
        "version": 1,
    },
    {
        "binding_id": "access_family_b",
        "actor_id": "family_demo_b",
        "role": "family",
        "building_id": None,
        "elder_id": "elder_demo_b",
        "status": "active",
        "version": 1,
    },
]

_ITERATIONS = 60_000
# ★ 轮数下限/上限：stored 串来自 DB，无钳制时恶意超大便能把 CPU 拖死（DoS）
_MIN_ITERATIONS = 1_024
_MAX_ITERATIONS = 1_000_000


def hash_password(password: str) -> str:
    """PBKDF2-SHA256 字符串：算法$轮数$盐$哈希，stdlib 实现不加新依赖。"""
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _ITERATIONS).hex()
    return f"pbkdf2_sha256${_ITERATIONS}${salt}${digest}"


def verify_hash(password: str, stored: str) -> bool:
    """常量时间比对；格式不对一律 False，不抛异常泄露存储细节。"""
    try:
        algorithm, iterations, salt, digest = stored.split("$")
        if algorithm != "pbkdf2_sha256":
            return False
        rounds = int(iterations)
        # ★ 越界直接拒绝，不是 clamp 后照算——clamp 仍要跑一次超大 PBKDF2，挡不住 DoS
        if not _MIN_ITERATIONS <= rounds <= _MAX_ITERATIONS:
            return False
        candidate = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), salt.encode(), rounds
        ).hex()
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate, digest)


def fill_memory(store: Any) -> None:
    """把固定种子灌进内存仓储的 dict（PlatformStore.__init__ 调用）。"""
    for room in ROOMS:
        store.rooms[room["room_id"]] = dict(room)
    for elder in ELDERS:
        store.elders[elder["elder_id"]] = dict(elder)
    for device in DEVICES:
        store.devices[device["device_id"]] = dict(device)
    for persona in PERSONAS:
        store.personas[persona["persona_id"]] = dict(persona)
    for username, account in ACCOUNTS.items():
        store.accounts[username] = dict(account)
    store.registration.update(REGISTRATIONS)
    for binding in ACCESS_BINDINGS:
        store.access_bindings[binding["binding_id"]] = dict(binding)


async def seed_sql(factory: async_sessionmaker[AsyncSession]) -> None:
    """幂等灌真库：按主键 merge，重跑不产生重复行；密码落哈希不落明文。"""
    async with factory() as session, session.begin():
        for room in ROOMS:
            await session.merge(Room(**room))
        # ★ personas 必须先于 elders：merge 每次都会为了取现有行触发 autoflush，
        #   elders.persona_id 有外键，先插长者会在空库上直接 FK 失败（旧库有残留行才侥幸通过）
        for persona in PERSONAS:
            await session.merge(Persona(**persona, name=None))
        for elder in ELDERS:
            await session.merge(Elder(**elder, name=None))
        for device in DEVICES:
            binding = device["binding"]
            await session.merge(
                Device(
                    device_id=device["device_id"],
                    label=device["label"],
                    status=device["status"],
                    version=device["version"],
                    room_id=None,
                    device_jwt=None,
                )
            )
            if binding is not None:
                await session.merge(DeviceBinding(**binding))
        for account in ACCOUNTS.values():
            await session.merge(
                PlatformAccount(
                    actor_id=account["actor_id"],
                    password=hash_password(account["password"]),
                    role=account["role"],
                )
            )
        for device_id, token in REGISTRATIONS.items():
            await session.merge(DeviceRegistration(device_id=device_id, registration_token=token))
        for binding in ACCESS_BINDINGS:
            await session.merge(AccessBinding(**binding))
