"""平台域真库仓储：PlatformRepository 的 PostgreSQL 实现。

读写 0003 五张平台表 + 旧表新列；不碰 0006 三表（成员 5 域）。
事务边界在本模块：CAS、绑定、撤销各自单事务；并发冲突由数据库唯一约束兜底。
会话 token 落库只存 SHA-256 哈希，密码落 PBKDF2 哈希，不留可复用明文秘密。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import hashlib
import logging
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.contracts.ports import AuthContext
from companion.domain.models import (
    AccessBinding,
    ConversationThread,
    Device,
    DeviceBinding,
    DeviceRegistration,
    Elder,
    Persona,
    PlatformAccount,
    PlatformSession,
    Room,
)
from companion.platform import seed
from companion.platform.http import ContractError
from companion.platform.repository import ID_FIELD, Session

_MODEL: dict[str, Any] = {
    "elders": Elder,
    "rooms": Room,
    "devices": Device,
    "personas": Persona,
    "access_bindings": AccessBinding,
}

LOG = logging.getLogger(__name__)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _binding_dict(row: DeviceBinding | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "device_id": row.device_id,
        "room_id": row.room_id,
        "bed_no": row.bed_no,
        "elder_id": row.elder_id,
        "binding_version": row.binding_version,
    }


def _device_dict(row: Device, binding: DeviceBinding | None) -> dict[str, Any]:
    return {
        "device_id": row.device_id,
        "label": row.label,
        "status": row.status,
        "version": row.version,
        "binding": _binding_dict(binding),
    }


def _room_dict(row: Room) -> dict[str, Any]:
    return {
        "room_id": row.room_id,
        "building_id": row.building_id,
        "room_label": row.room_label,
        "bed_count": row.bed_count,
        "status": row.status,
        "version": row.version,
    }


def _elder_dict(row: Elder) -> dict[str, Any]:
    return {
        "elder_id": row.elder_id,
        "display_name": row.display_name,
        "status": row.status,
        "version": row.version,
    }


def _persona_dict(row: Persona) -> dict[str, Any]:
    return {
        "persona_id": row.persona_id,
        "display_name": row.display_name,
        "vrm_ref": row.vrm_ref,
        "voice_ref": row.voice_ref,
        "status": row.status,
        "version": row.version,
    }


def _access_dict(row: AccessBinding) -> dict[str, Any]:
    return {
        "binding_id": row.binding_id,
        "actor_id": row.actor_id,
        "role": row.role,
        "building_id": row.building_id,
        "elder_id": row.elder_id,
        "status": row.status,
        "version": row.version,
    }


# ★ 行→DTO 映射统一签名，mypy 不再把混合函数类型 join 成 object
_MAPPERS: dict[str, Callable[[Any], dict[str, Any]]] = {
    "elders": _elder_dict,
    "rooms": _room_dict,
    "personas": _persona_dict,
    "access_bindings": _access_dict,
    "devices": lambda row: _device_dict(row, None),
}


class SqlPlatformRepository:
    """真库实现；构造注入会话工厂，不自己读配置、不自己建引擎。"""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    @asynccontextmanager
    async def _tx(self) -> AsyncIterator[AsyncSession]:
        # ★ 连不上库统一转 503，不让连接异常变成 500 泄露内部细节
        try:
            async with self._factory() as session, session.begin():
                yield session
        except (OperationalError, InterfaceError, OSError) as error:
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "平台数据库暂不可用。") from error

    async def verify_password(self, username: str, password: str) -> dict[str, Any] | None:
        async with self._tx() as session:
            row = await session.get(PlatformAccount, username)
            if row is None or not seed.verify_hash(password, row.password):
                return None
            return {"actor_id": row.actor_id, "role": row.role}

    async def get_registration(self, device_id: str) -> str | None:
        async with self._tx() as session:
            row = await session.get(DeviceRegistration, device_id)
            return row.registration_token if row is not None else None

    async def upsert_registration(self, device_id: str, token: str) -> bool:
        async with self._tx() as session:
            # 外键指向 devices；设备不存在时返回 False，避免 IntegrityError 变成 500
            if await session.get(Device, device_id) is None:
                return False
            row = await session.get(DeviceRegistration, device_id)
            if row is None:
                session.add(DeviceRegistration(device_id=device_id, registration_token=token))
            else:
                row.registration_token = token
            return True

    async def create_session(self, context: AuthContext) -> tuple[str, datetime]:
        token = secrets.token_urlsafe(32)
        expires_at = datetime.now(UTC) + timedelta(hours=1)
        async with self._tx() as session:
            session.add(
                PlatformSession(
                    token=_token_hash(token),
                    actor_id=context.actor_id,
                    role=context.role,
                    device_id=context.device_id,
                    room_id=context.room_id,
                    elder_id=context.elder_id,
                    binding_version=context.binding_version,
                    identity_mode=context.identity_mode,
                    expires_at=expires_at,
                )
            )
        return token, expires_at

    async def get_session(self, token: str) -> Session | None:
        async with self._tx() as session:
            row = await session.get(PlatformSession, _token_hash(token))
            if row is None:
                return None
            if row.expires_at <= datetime.now(UTC):
                await session.delete(row)
                return None
            context = AuthContext(
                actor_id=row.actor_id,
                role=row.role,
                device_id=row.device_id,
                room_id=row.room_id,
                elder_id=row.elder_id,
                binding_version=row.binding_version,
                identity_mode=row.identity_mode,
            )
            return Session(context=context, expires_at=row.expires_at)

    async def delete_session(self, token: str) -> None:
        async with self._tx() as session:
            row = await session.get(PlatformSession, _token_hash(token))
            if row is not None:
                await session.delete(row)

    async def replace_session_context(self, token: str, context: AuthContext) -> bool:
        async with self._tx() as session:
            row = await session.get(PlatformSession, _token_hash(token))
            if row is None:
                return False
            row.elder_id = context.elder_id
            row.identity_mode = context.identity_mode
            return True

    async def get_device(self, device_id: str) -> dict[str, Any] | None:
        async with self._tx() as session:
            row = await session.get(Device, device_id)
            if row is None:
                return None
            binding = await session.get(DeviceBinding, device_id)
            return _device_dict(row, binding)

    async def get_room(self, room_id: str) -> dict[str, Any] | None:
        async with self._tx() as session:
            row = await session.get(Room, room_id)
            return _room_dict(row) if row is not None else None

    async def list_entities(self, kind: str) -> list[dict[str, Any]]:
        async with self._tx() as session:
            if kind == "devices":
                rows = (await session.execute(select(Device).order_by(Device.device_id))).scalars()
                result = []
                for row in rows:
                    binding = await session.get(DeviceBinding, row.device_id)
                    result.append(_device_dict(row, binding))
                return result
            model: Any = _MODEL[kind]
            rows = (
                await session.execute(select(model).order_by(getattr(model, ID_FIELD[kind])))
            ).scalars()
            return [_MAPPERS[kind](row) for row in rows]

    async def get_entity(self, kind: str, entity_id: str) -> dict[str, Any] | None:
        if kind == "devices":
            return await self.get_device(entity_id)
        async with self._tx() as session:
            row = await session.get(_MODEL[kind], entity_id)
            if row is None:
                return None
            return _MAPPERS[kind](row)

    async def create_entity(self, kind: str, prefix: str, entity: dict[str, Any]) -> dict[str, Any]:
        new_id = f"{prefix}_{secrets.token_hex(6)}"
        async with self._tx() as session:
            if kind == "elders":
                row: Any = Elder(elder_id=new_id, name=None, version=1, **entity)
            elif kind == "rooms":
                row = Room(room_id=new_id, occupant_ids=[], version=1, **entity)
            elif kind == "devices":
                row = Device(device_id=new_id, room_id=None, device_jwt=None, version=1, **entity)
            elif kind == "personas":
                row = Persona(persona_id=new_id, name=None, version=1, **entity)
            else:
                raise ContractError(400, "UNKNOWN_OPERATION", "未实现的平台操作。")
            session.add(row)
            await session.flush()
            return _MAPPERS[kind](row)

    async def update_entity(
        self, kind: str, entity_id: str, changes: dict[str, Any], expected_version: int
    ) -> dict[str, Any]:
        async with self._tx() as session:
            model: Any = _MODEL[kind]
            row = (
                await session.execute(
                    select(model)
                    .where(getattr(model, ID_FIELD[kind]) == entity_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                raise ContractError(404, "NOT_FOUND", "资源不存在。")
            if expected_version != row.version:
                raise ContractError(409, "VERSION_CONFLICT", "资源已被他人修改，请刷新后重试。")
            if kind == "rooms":
                new_bed_count = changes.get("bed_count", row.bed_count)
                occupied = (
                    await session.execute(
                        select(DeviceBinding.bed_no).where(
                            DeviceBinding.room_id == entity_id,
                            DeviceBinding.bed_no > new_bed_count,
                        )
                    )
                ).first()
                if occupied is not None:
                    raise ContractError(409, "STATE_CONFLICT", "减小容量会影响现有床位占用。")
            for key, value in changes.items():
                setattr(row, key, value)
            row.version += 1
            await session.flush()
            if kind == "devices":
                # ★ 改设备标签不能丢当前绑定，DTO 必须与内存版同形
                binding = await session.get(DeviceBinding, entity_id)
                return _device_dict(row, binding)
            return _MAPPERS[kind](row)

    async def bind_device(
        self,
        device_id: str,
        room_id: str,
        bed_no: int,
        elder_id: str | None,
        expected_version: int,
    ) -> dict[str, Any]:
        try:
            async with self._tx() as session:
                device = (
                    await session.execute(
                        select(Device).where(Device.device_id == device_id).with_for_update()
                    )
                ).scalar_one_or_none()
                if device is None:
                    raise ContractError(404, "NOT_FOUND", "设备不存在。")
                if expected_version != device.version:
                    raise ContractError(409, "VERSION_CONFLICT", "设备信息已变更，请刷新后重试。")
                room = await session.get(Room, room_id)
                if room is None or room.status != "active":
                    raise ContractError(404, "NOT_FOUND", "房间不存在或已停用。")
                if bed_no > room.bed_count:
                    raise ContractError(409, "STATE_CONFLICT", "床位号超出房间容量。")
                if elder_id is not None and await session.get(Elder, elder_id) is None:
                    raise ContractError(404, "NOT_FOUND", "长者档案不存在。")
                occupied = (
                    await session.execute(
                        select(DeviceBinding.device_id).where(
                            DeviceBinding.room_id == room_id,
                            DeviceBinding.bed_no == bed_no,
                            DeviceBinding.device_id != device_id,
                        )
                    )
                ).first()
                if occupied is not None:
                    raise ContractError(409, "STATE_CONFLICT", "该床位已被其它设备占用。")
                previous = await session.get(DeviceBinding, device_id)
                version = previous.binding_version + 1 if previous is not None else 1
                if previous is None:
                    previous = DeviceBinding(device_id=device_id)
                    session.add(previous)
                previous.room_id = room_id
                previous.bed_no = bed_no
                previous.elder_id = elder_id
                previous.binding_version = version
                device.version += 1
                await session.flush()
                return _binding_dict(previous) or {}
        except IntegrityError as error:
            # ★ 并发换绑撞 uq_device_bindings_room_bed：数据库兜底转 409
            raise ContractError(409, "STATE_CONFLICT", "该床位已被其它设备占用。") from error

    async def create_access_binding(self, entity: dict[str, Any]) -> dict[str, Any]:
        new_id = f"access_{secrets.token_hex(6)}"
        try:
            async with self._tx() as session:
                duplicate = (
                    await session.execute(
                        select(AccessBinding.binding_id).where(
                            AccessBinding.actor_id == entity["actor_id"],
                            AccessBinding.role == entity["role"],
                            AccessBinding.building_id == entity["building_id"],
                            AccessBinding.elder_id == entity["elder_id"],
                            AccessBinding.status == "active",
                        )
                    )
                ).first()
                if duplicate is not None:
                    raise ContractError(409, "STATE_CONFLICT", "重复的有效授权关系。")
                row = AccessBinding(binding_id=new_id, status="active", version=1, **entity)
                session.add(row)
                await session.flush()
                return _access_dict(row)
        except IntegrityError as error:
            raise ContractError(409, "STATE_CONFLICT", "重复的有效授权关系。") from error

    async def revoke_access_binding(self, binding_id: str) -> dict[str, Any]:
        async with self._tx() as session:
            row = (
                await session.execute(
                    select(AccessBinding)
                    .where(AccessBinding.binding_id == binding_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if row is None:
                raise ContractError(404, "NOT_FOUND", "授权关系不存在。")
            row.status = "revoked"
            row.version += 1
            await session.flush()
            return _access_dict(row)

    async def current_binding_version(self, device_id: str) -> int | None:
        async with self._tx() as session:
            row = await session.get(DeviceBinding, device_id)
            return row.binding_version if row is not None else None

    async def room_candidates(self, device_id: str) -> list[str]:
        async with self._tx() as session:
            binding = await session.get(DeviceBinding, device_id)
            if binding is None:
                return []
            # ★ 住客列表优先：双人间只有一块平板、床位未绑个人时，候选只能来自 rooms.occupant_ids
            candidates: list[str] = []
            room = await session.get(Room, binding.room_id)
            if room is not None:
                for occupant_id in room.occupant_ids or []:
                    if occupant_id and occupant_id not in candidates:
                        candidates.append(occupant_id)
            rows = (
                await session.execute(
                    select(DeviceBinding.elder_id).where(
                        DeviceBinding.room_id == binding.room_id,
                        DeviceBinding.elder_id.is_not(None),
                    )
                )
            ).scalars()
            for elder_id in rows:
                if elder_id is not None and elder_id not in candidates:
                    candidates.append(elder_id)
            return candidates

    async def building_of_elder(self, elder_id: str) -> str | None:
        """长者所属楼栋；多台有效绑定时歧义返回 None（与 device_of_elder 同策略）。

        原实现 .first() 无排序无过滤：换设备没解绑会留多条绑定，取到停用设备/旧房间
        的楼栋 → 工单填错楼栋、护工按错楼栋被授权放进来。这里 limit(2) 只判歧义，不猜。
        """
        async with self._tx() as session:
            rows = (
                (
                    await session.execute(
                        select(Room.building_id)
                        .join(DeviceBinding, DeviceBinding.room_id == Room.room_id)
                        .join(Device, Device.device_id == DeviceBinding.device_id)
                        .where(
                            DeviceBinding.elder_id == elder_id,
                            Device.status == "active",
                        )
                        .limit(2)
                    )
                )
                .scalars()
                .all()
            )
        if len(rows) > 1:
            # ★ 只记数量不记 elder_id：日志不出现长者标识
            LOG.warning("elder has multiple active devices; building resolution skipped")
            return None
        return rows[0] if rows else None

    async def persona_of_elder(self, elder_id: str) -> dict[str, Any] | None:
        async with self._tx() as session:
            persona_id = (
                await session.execute(select(Elder.persona_id).where(Elder.elder_id == elder_id))
            ).scalar_one_or_none()
            if not persona_id:
                return None
            row = await session.get(Persona, persona_id)
            if row is None or row.status != "active":
                return None
            return _persona_dict(row)

    async def device_of_elder(self, elder_id: str) -> str | None:
        """长者当前可派单的平板（care 提醒调度用）。

        limit(2) 只为判歧义：真库没有 elder_id 唯一约束，换平板没解绑会留两条绑定，
        这时返回 None 让调度走到期转单，不按 binding_version 猜。
        """
        async with self._tx() as session:
            rows = (
                (
                    await session.execute(
                        select(DeviceBinding.device_id)
                        .join(Device, Device.device_id == DeviceBinding.device_id)
                        .where(
                            DeviceBinding.elder_id == elder_id,
                            Device.status == "active",
                        )
                        .limit(2)
                    )
                )
                .scalars()
                .all()
            )
        if len(rows) > 1:
            # ★ 只记数量不记 elder_id：日志不出现长者标识
            LOG.warning("elder has multiple active devices; reminder dispatch skipped")
            return None
        return rows[0] if rows else None

    async def get_active_binding_for(self, actor_id: str) -> dict[str, Any] | None:
        """actor 当前有效的授权关系（登录注入 elder_id 用）。

        同一 actor 有多条 active 时按 binding_id 取第一条，与内存实现"插入顺序取首条"
        的可观测结果一致；不排序 PG 返回顺序未定义，登录上下文会随查询计划漂移。
        """
        async with self._tx() as session:
            row = (
                await session.execute(
                    select(AccessBinding)
                    .where(
                        AccessBinding.actor_id == actor_id,
                        AccessBinding.status == "active",
                    )
                    .order_by(AccessBinding.binding_id)
                    .limit(1)
                )
            ).scalar_one_or_none()
        if row is None:
            return None
        return {
            "binding_id": row.binding_id,
            "actor_id": row.actor_id,
            "role": row.role,
            "building_id": row.building_id,
            "elder_id": row.elder_id,
            "status": row.status,
            "version": row.version,
        }

    async def has_access(self, actor_id: str, elder_id: str) -> bool:
        async with self._tx() as session:
            row = (
                await session.execute(
                    select(AccessBinding.binding_id).where(
                        AccessBinding.actor_id == actor_id,
                        AccessBinding.elder_id == elder_id,
                        AccessBinding.status == "active",
                    )
                )
            ).first()
            return row is not None

    async def has_building_access(self, actor_id: str, building_id: str) -> bool:
        async with self._tx() as session:
            row = (
                await session.execute(
                    select(AccessBinding.binding_id).where(
                        AccessBinding.actor_id == actor_id,
                        AccessBinding.building_id == building_id,
                        AccessBinding.status == "active",
                    )
                )
            ).first()
            return row is not None

    def active_work_order_scope(self, actor: AuthContext) -> Select[str | None]:
        """Provide a live, composable platform scope for Care to apply in SQL."""
        scope_id = AccessBinding.building_id if actor.role == "staff" else AccessBinding.elder_id
        return select(scope_id).where(
            AccessBinding.actor_id == actor.actor_id,
            AccessBinding.role == actor.role,
            AccessBinding.status == "active",
            scope_id.is_not(None),
        )

    def active_elder_scope(self, actor: AuthContext) -> Select[str | None]:
        """按 actor 收窄可见长者，供 care 的 plans/changes/health 读侧在 SQL 层过滤。

        为什么不能复用 active_work_order_scope：那个对 staff 返回的是**楼栋**，
        用药计划/健康记录都按 elder_id 过滤，拿楼栋去 in_ 永远是空集。

        device 必须单列一支：设备没有 access_binding 行，套下面的 doctor 分支
        会得到空集，而 `list_plans` 的 roles 里就有 device —— 平板查看自己的
        用药计划会变成空列表。generic 设备因 elder_id 为空自然得空集，
        与"未确认身份不读个人数据"一致。
        """
        if actor.role == "device":
            return select(DeviceBinding.elder_id).where(
                DeviceBinding.device_id == actor.device_id,
                DeviceBinding.elder_id.is_not(None),
            )
        if actor.role == "staff":
            return (
                select(DeviceBinding.elder_id)
                .join(Room, Room.room_id == DeviceBinding.room_id)
                .join(AccessBinding, AccessBinding.building_id == Room.building_id)
                .where(
                    AccessBinding.actor_id == actor.actor_id,
                    AccessBinding.role == "staff",
                    AccessBinding.status == "active",
                    DeviceBinding.elder_id.is_not(None),
                )
            )
        return select(AccessBinding.elder_id).where(
            AccessBinding.actor_id == actor.actor_id,
            AccessBinding.role == actor.role,
            AccessBinding.status == "active",
            AccessBinding.elder_id.is_not(None),
        )

    async def building_of_room(self, room_id: str) -> str | None:
        """房间所属楼栋；设备侧建工单要补 building_id，否则看板按楼栋过滤看不到单。"""
        async with self._tx() as session:
            room = await session.get(Room, room_id)
            return room.building_id if room is not None else None

    async def device_room_of_elder(self, elder_id: str) -> tuple[str, str] | None:
        """长者当前可派单的平板与物理房间（通话超时/拒接兜底建单用）。

        与 device_of_elder 同策略：只认 status=active 的设备，多台绑定属数据异常，
        返回 None 让调用方放弃建单——猜一台会把兜底工单挂到已收起来的旧平板、
        旧房间上，护工按错房间跑空。
        """
        async with self._tx() as session:
            rows = (
                await session.execute(
                    select(DeviceBinding.device_id, DeviceBinding.room_id)
                    .join(Device, Device.device_id == DeviceBinding.device_id)
                    .where(
                        DeviceBinding.elder_id == elder_id,
                        Device.status == "active",
                    )
                    .limit(2)
                )
            ).all()
        if len(rows) != 1:
            if len(rows) > 1:
                # ★ 只记数量不记 elder_id：日志不出现长者标识
                LOG.warning("elder has multiple active devices; call fallback order skipped")
            return None
        return rows[0][0], rows[0][1]

    async def owns_active_thread(self, thread_id: str, actor: AuthContext) -> bool:
        """Check a persisted session against the authenticated device and elder."""
        if actor.role != "device" or actor.identity_mode != "verified":
            return False
        if actor.elder_id is None or actor.device_id is None:
            return False
        async with self._tx() as session:
            return (
                await session.scalar(
                    select(ConversationThread.thread_id).where(
                        ConversationThread.thread_id == thread_id,
                        ConversationThread.elder_id == actor.elder_id,
                        ConversationThread.device_id == actor.device_id,
                        ConversationThread.ended_at.is_(None),
                    )
                )
                is not None
            )
