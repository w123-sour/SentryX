"""声纹注册与同意审计的真库写入口（`0010` 起的落库路径）。

设计边界：

- **只做注册/撤销的事实落库**，不碰向量。真实向量在语音服务进程里，业务库不落
  （PRD §13、硬规则「语音进程边界」）；
- **同一长者只允许一条有效声纹**：重注册在同一事务里先把旧行置 `revoked_at`，
  再插新行；并发抢同一位长者时由部分唯一索引 `uq_voiceprints_elder_active` 兜底，
  冲突转 409，不让 `IntegrityError` 冒成 500；
- **同意审计与注册同事务**：审计写不进去，注册就整体回滚——不允许「有向量没同意记录」；
- **装配顺序（成员 4 定稿，接 `POST /platform/voiceprints` 时按这个来）**：先调 8766
  `enroll`（`voiceprint_ref` 恒定、覆盖写），成功后再写库；8766 失败直接 503、库里什么都不留；
  写库 409（并发输家）不做补偿删除——ref 恒定，8766 里那条向量只可能属于同一长者，
  赢家的有效记录就是它的同意依据，删了反而误伤；
- **不接收 `elder_id` 以外的身份参数**：`elder_id` 必须由调用方从
  `runtime_context` / 授权层取，本模块不校验也不推断（硬规则「语音服务不授权」）。

权限口径与 AGENTS.md 第六章矩阵一致：长者端设备（本人）与护工（退房/补录）可操作，
家属与未知身份一律 403。
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError, InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.domain.models import Voiceprint, VoiceprintConsent
from companion.platform.http import ContractError
from companion.platform.voiceprint_api import DEFAULT_TTL
from companion.security.auth import IdentityType

CONSENT_ACTIONS = ("enroll", "revoke", "renew")
CONSENT_METHODS = ("voice", "staff_token")
# operator 不在 IdentityType（那是发 token 的身份类型），此处按平台账号角色字面量放行
_ALLOWED_ROLES = (IdentityType.DEVICE.value, IdentityType.STAFF.value, "operator")


def consent_id() -> str:
    """`vpc_` + 24 位 hex，与 `vpr_` / `cnd_` 同一命名口径。"""
    return f"vpc_{secrets.token_hex(12)}"


def _is_unique_violation(error: IntegrityError) -> bool:
    """只认 PostgreSQL unique_violation(23505)；asyncpg 看 sqlstate、psycopg 看 pgcode。"""
    orig = error.orig
    return (getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)) == "23505"


def ensure_consent_allowed(actor_role: str, action: str) -> None:
    """越权在写库之前就拒掉：家属看不到也动不了声纹。"""
    if actor_role not in _ALLOWED_ROLES:
        raise ContractError(403, "VOICEPRINT_FORBIDDEN", "只有长者端设备与护工可以操作声纹。")
    if action not in CONSENT_ACTIONS:
        raise ContractError(422, "VOICEPRINT_CONSENT_INVALID", "未知的声纹同意动作。")


def _row_dict(row: Voiceprint) -> dict[str, Any]:
    return {
        "voiceprint_id": row.id,
        "elder_id": row.elder_id,
        "sample_url": row.sample_url,
        "created_at": row.created_at,
        "expires_at": row.expires_at,
        "revoked_at": row.revoked_at,
    }


def _consent_dict(row: VoiceprintConsent) -> dict[str, Any]:
    return {
        "consent_id": row.consent_id,
        "elder_id": row.elder_id,
        "actor_id": row.actor_id,
        "actor_role": row.actor_role,
        "action": row.action,
        "method": row.method,
        "note": row.note,
        "created_at": row.created_at,
    }


class SqlVoiceprintRegistry:
    """`voiceprints` + `voiceprint_consents` 的唯一写入口；会话工厂外部注入。"""

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    @property
    def session_factory(self) -> async_sessionmaker[AsyncSession]:
        """暴露会话工厂：只给测试与诊断验证「库层不变量」用，业务不得绕过写入口。"""
        return self._factory

    @asynccontextmanager
    async def _tx(self) -> AsyncIterator[AsyncSession]:
        # 连不上库统一 503，别让连接异常变成 500 泄露内部细节
        try:
            async with self._factory() as session, session.begin():
                yield session
        except (OperationalError, InterfaceError, OSError) as error:
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "平台数据库暂不可用。") from error

    async def enroll(
        self,
        *,
        elder_id: str,
        actor_id: str,
        actor_role: str,
        method: str,
        sample_url: str | None = None,
        ttl: timedelta = DEFAULT_TTL,
        note: str | None = None,
    ) -> dict[str, Any]:
        """注册（或重注册）声纹：旧行撤销、新行生效、审计同事务落库。"""
        ensure_consent_allowed(actor_role, "enroll")
        if method not in CONSENT_METHODS:
            raise ContractError(422, "VOICEPRINT_CONSENT_INVALID", "未知的声纹同意方式。")
        if not elder_id:
            raise ContractError(422, "VOICEPRINT_ELDER_REQUIRED", "缺少 elder_id。")

        now = datetime.now(UTC)
        try:
            async with self._tx() as session:
                revoked = cast(
                    CursorResult[Any],
                    await session.execute(
                        update(Voiceprint)
                        .where(Voiceprint.elder_id == elder_id, Voiceprint.revoked_at.is_(None))
                        .values(revoked_at=now)
                    ),
                )
                row = Voiceprint(
                    elder_id=elder_id,
                    sample_url=sample_url,
                    created_at=now,
                    expires_at=now + ttl,
                    revoked_at=None,
                )
                session.add(row)
                consent = VoiceprintConsent(
                    consent_id=consent_id(),
                    elder_id=elder_id,
                    actor_id=actor_id,
                    actor_role=actor_role,
                    action="enroll",
                    method=method,
                    note=note,
                    created_at=now,
                )
                session.add(consent)
                await session.flush()
                enrolled = _row_dict(row)
                enrolled["consent_id"] = consent.consent_id
                # 交给 API 层填 `revoked_previous`：重注册 = 撤销旧行 + 插新行
                enrolled["revoked_previous"] = (revoked.rowcount or 0) > 0
                return enrolled
        except IntegrityError as error:
            # 并发重注册撞上部分唯一索引：后到的整体回滚，调用方重试或先撤销
            # 只有 unique_violation(23505) 才是「已有有效声纹」；其它约束失败
            # （CHECK / FK / NOT NULL）原样抛出记 500，别伪装成"先撤销再注册"
            if not _is_unique_violation(error):
                raise
            raise ContractError(
                409, "VOICEPRINT_CONFLICT", "该长者已有有效声纹，请先撤销再注册。"
            ) from error

    async def revoke(
        self,
        *,
        elder_id: str,
        actor_id: str,
        actor_role: str,
        method: str,
        note: str | None = None,
    ) -> datetime:
        """撤销有效声纹（软删除），返回撤销时刻；没有有效声纹回 404。"""
        ensure_consent_allowed(actor_role, "revoke")
        if method not in CONSENT_METHODS:
            raise ContractError(422, "VOICEPRINT_CONSENT_INVALID", "未知的声纹同意方式。")

        now = datetime.now(UTC)
        async with self._tx() as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    update(Voiceprint)
                    .where(Voiceprint.elder_id == elder_id, Voiceprint.revoked_at.is_(None))
                    .values(revoked_at=now, vector_delete_pending=True)
                ),
            )
            affected = result.rowcount or 0
            if affected == 0:
                raise ContractError(404, "VOICEPRINT_NOT_FOUND", "该长者没有有效声纹。")
            session.add(
                VoiceprintConsent(
                    consent_id=consent_id(),
                    elder_id=elder_id,
                    actor_id=actor_id,
                    actor_role=actor_role,
                    action="revoke",
                    method=method,
                    note=note,
                    created_at=now,
                )
            )
            return now

    async def clear_vector_pending(self, elder_id: str) -> None:
        """擦除成功后清待办标记；失败时留着，运维按 `vector_delete_pending=true` 补删。"""
        async with self._tx() as session:
            await session.execute(
                update(Voiceprint)
                .where(Voiceprint.elder_id == elder_id, Voiceprint.revoked_at.is_not(None))
                .values(vector_delete_pending=False)
            )

    async def active(self, elder_id: str) -> dict[str, Any] | None:
        """当前有效声纹；被撤销或已过期都算没有。"""
        async with self._tx() as session:
            row = (
                await session.execute(
                    select(Voiceprint).where(
                        Voiceprint.elder_id == elder_id,
                        Voiceprint.revoked_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                return None
            payload = _row_dict(row)
            expires_at = row.expires_at
            payload["expired"] = expires_at is not None and expires_at <= datetime.now(UTC)
            return payload

    async def consents(self, elder_id: str, limit: int = 20) -> list[dict[str, Any]]:
        """按时间倒序取同意审计行；只读，不做任何清理。"""
        async with self._tx() as session:
            rows = (
                (
                    await session.execute(
                        select(VoiceprintConsent)
                        .where(VoiceprintConsent.elder_id == elder_id)
                        .order_by(
                            VoiceprintConsent.created_at.desc(),
                            VoiceprintConsent.consent_id.desc(),
                        )
                        .limit(max(1, min(limit, 100)))
                    )
                )
                .scalars()
                .all()
            )
            return [_consent_dict(row) for row in rows]
