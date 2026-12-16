"""`0010` 声纹同意审计：唯一有效行、软删除、越权拒绝。

口径：

- **策略层**（`ensure_consent_allowed`、`consent_id`）不连库，CI 恒跑；
- **真库层**（注册/撤销/查询）只有配了 `TEST_DATABASE_URL` 才跑，与 `test_platform_real`
  同一约定；没配就跳过，不让本地无库环境变红；
- **409 映射**用一个必抛 `IntegrityError` 的假会话验证：并发重注册撞部分唯一索引时
  必须转 `VOICEPRINT_CONFLICT`，不能把 `IntegrityError` 冒成 500。
"""

from __future__ import annotations

import os
from collections.abc import AsyncGenerator
from datetime import datetime
from typing import Any, cast

import pytest
import pytest_asyncio
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from companion.domain.models import Elder, Voiceprint, VoiceprintConsent
from companion.platform.http import ContractError
from companion.platform.voiceprint_registry import (
    SqlVoiceprintRegistry,
    consent_id,
    ensure_consent_allowed,
)

ELDER = "elder_vp_consent_test"
ACTOR = "pad_demo_01"


@pytest_asyncio.fixture
async def registry() -> AsyncGenerator[SqlVoiceprintRegistry, None]:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL 未配置，跳过真库回归")
    engine = create_async_engine(url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session, session.begin():
        await session.execute(delete(VoiceprintConsent).where(VoiceprintConsent.elder_id == ELDER))
        await session.execute(delete(Voiceprint).where(Voiceprint.elder_id == ELDER))
        await session.execute(delete(Elder).where(Elder.elder_id == ELDER))
        session.add(Elder(elder_id=ELDER, display_name="声纹测试长者", status="active"))
    yield SqlVoiceprintRegistry(factory)
    await engine.dispose()


def test_consent_id_shape() -> None:
    first, second = consent_id(), consent_id()
    assert first.startswith("vpc_")
    assert len(first) == len("vpc_") + 24
    assert first != second


def test_family_cannot_touch_voiceprint() -> None:
    with pytest.raises(ContractError) as caught:
        ensure_consent_allowed("family", "enroll")
    assert caught.value.status_code == 403


def test_unknown_action_rejected() -> None:
    with pytest.raises(ContractError) as caught:
        ensure_consent_allowed("device", "transfer")
    assert caught.value.status_code == 422


def test_device_and_staff_allowed() -> None:
    ensure_consent_allowed("device", "enroll")
    ensure_consent_allowed("staff", "revoke")


def test_operator_allowed() -> None:
    """b139183 方案 B：运营可管声纹，策略层放行 operator（库层 CHECK 0017 同步）。"""
    ensure_consent_allowed("operator", "enroll")
    ensure_consent_allowed("operator", "revoke")


class _PgConstraintError(Exception):
    """冒充 asyncpg 约束错误：带 sqlstate，供注册器区分 unique_violation。"""

    def __init__(self, sqlstate: str, message: str) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


class _FakeTxn:
    async def __aenter__(self) -> _FakeTxn:
        return self

    async def __aexit__(self, *_exc: object) -> bool:
        return False


class _BoomSession:
    """只做一件事：执行时抛 IntegrityError，验证 409 映射。"""

    def __init__(self, sqlstate: str = "23505") -> None:
        self._sqlstate = sqlstate

    def begin(self) -> _FakeTxn:
        return _FakeTxn()

    async def execute(self, *_args: object, **_kwargs: object) -> Any:
        raise IntegrityError(
            "INSERT INTO voiceprints", {}, _PgConstraintError(self._sqlstate, "constraint")
        )

    def add(self, _obj: object) -> None:
        return None

    async def flush(self) -> None:
        return None


class _BoomFactory:
    def __init__(self, sqlstate: str = "23505") -> None:
        self._sqlstate = sqlstate

    def __call__(self) -> _BoomFactory:
        return self

    async def __aenter__(self) -> _BoomSession:
        return _BoomSession(self._sqlstate)

    async def __aexit__(self, *_exc: object) -> bool:
        return False


async def test_conflict_maps_to_409() -> None:
    factory = cast("async_sessionmaker[AsyncSession]", _BoomFactory())
    registry = SqlVoiceprintRegistry(factory)
    with pytest.raises(ContractError) as caught:
        await registry.enroll(elder_id=ELDER, actor_id=ACTOR, actor_role="device", method="voice")
    assert caught.value.status_code == 409
    assert caught.value.code == "VOICEPRINT_CONFLICT"


async def test_non_unique_integrity_error_is_not_409() -> None:
    """CHECK 违反（23514）等非唯一约束错误不能被伪装成「已有有效声纹」409。"""
    factory = cast("async_sessionmaker[AsyncSession]", _BoomFactory("23514"))
    registry = SqlVoiceprintRegistry(factory)
    with pytest.raises(IntegrityError):
        await registry.enroll(elder_id=ELDER, actor_id=ACTOR, actor_role="operator", method="voice")


async def test_operator_enroll_and_revoke_is_audited(
    registry: SqlVoiceprintRegistry,
) -> None:
    """真库回归：operator 角色注册/撤销都能写进 voiceprint_consents（0017 放开 CHECK）。"""
    enrolled = await registry.enroll(
        elder_id=ELDER, actor_id="operator_demo_a", actor_role="operator", method="voice"
    )
    assert enrolled["revoked_previous"] is False
    assert (await registry.active(ELDER)) is not None

    revoked_at = await registry.revoke(
        elder_id=ELDER, actor_id="operator_demo_a", actor_role="operator", method="voice"
    )
    assert isinstance(revoked_at, datetime)
    assert await registry.active(ELDER) is None

    consents = await registry.consents(ELDER)
    assert [row["action"] for row in consents][:2] == ["revoke", "enroll"]
    assert all(row["actor_role"] == "operator" for row in consents[:2])


async def test_family_enroll_rejected_before_db() -> None:
    # 假工厂也会抛 IntegrityError；若先走到库，这里会变成 409 而不是 403
    registry = SqlVoiceprintRegistry(cast("async_sessionmaker[AsyncSession]", _BoomFactory()))
    with pytest.raises(ContractError) as caught:
        await registry.enroll(
            elder_id=ELDER, actor_id="family-1", actor_role="family", method="voice"
        )
    assert caught.value.status_code == 403


async def test_enroll_twice_keeps_single_active(
    registry: SqlVoiceprintRegistry,
) -> None:
    first = await registry.enroll(
        elder_id=ELDER, actor_id=ACTOR, actor_role="device", method="voice"
    )
    second = await registry.enroll(
        elder_id=ELDER, actor_id="staff-1", actor_role="staff", method="staff_token"
    )
    assert second["voiceprint_id"] != first["voiceprint_id"]

    active = await registry.active(ELDER)
    assert active is not None
    assert active["voiceprint_id"] == second["voiceprint_id"]
    assert active["expired"] is False

    consents = await registry.consents(ELDER)
    assert [row["action"] for row in consents][:2] == ["enroll", "enroll"]
    assert consents[0]["actor_role"] == "staff"
    assert consents[0]["method"] == "staff_token"


async def test_partial_index_blocks_two_active_rows(
    registry: SqlVoiceprintRegistry,
) -> None:
    """绕过注册器直接写两条有效行，数据库必须拒绝——这是最后一道闸门。"""
    await registry.enroll(elder_id=ELDER, actor_id=ACTOR, actor_role="device", method="voice")
    factory = registry.session_factory
    with pytest.raises(IntegrityError):
        async with factory() as session, session.begin():
            session.add(Voiceprint(elder_id=ELDER, sample_url=None, revoked_at=None))


async def test_revoke_is_soft_delete_and_audited(
    registry: SqlVoiceprintRegistry,
) -> None:
    enrolled = await registry.enroll(
        elder_id=ELDER, actor_id=ACTOR, actor_role="device", method="voice"
    )
    revoked_at = await registry.revoke(
        elder_id=ELDER, actor_id="staff-2", actor_role="staff", method="staff_token"
    )
    assert isinstance(revoked_at, datetime)
    assert await registry.active(ELDER) is None

    factory = registry.session_factory
    async with factory() as session:
        rows = (
            (await session.execute(select(Voiceprint).where(Voiceprint.elder_id == ELDER)))
            .scalars()
            .all()
        )
    assert len(rows) == 1
    assert rows[0].id == enrolled["voiceprint_id"]
    assert rows[0].revoked_at is not None

    consents = await registry.consents(ELDER)
    assert consents[0]["action"] == "revoke"
    assert consents[0]["actor_id"] == "staff-2"


async def test_default_ttl_is_one_year(
    registry: SqlVoiceprintRegistry,
) -> None:
    """向量长期落盘，库里的有效期按年记；写 72 小时会让记录第二天就"过期"。"""
    enrolled = await registry.enroll(
        elder_id=ELDER, actor_id=ACTOR, actor_role="device", method="voice"
    )
    delta = enrolled["expires_at"] - enrolled["created_at"]
    assert 364 <= delta.days <= 366


async def test_revoke_without_active_returns_404(
    registry: SqlVoiceprintRegistry,
) -> None:
    with pytest.raises(ContractError) as caught:
        await registry.revoke(elder_id=ELDER, actor_id=ACTOR, actor_role="device", method="voice")
    assert caught.value.status_code == 404


async def test_check_constraint_rejects_unknown_role(
    registry: SqlVoiceprintRegistry,
) -> None:
    """绕过写入口直接塞未知角色/家属：库层 CHECK 必须拒绝，审计表不留野值。"""
    for role in ("admin", "family"):
        with pytest.raises(IntegrityError):
            async with registry.session_factory() as session, session.begin():
                session.add(
                    VoiceprintConsent(
                        consent_id=consent_id(),
                        elder_id=ELDER,
                        actor_id=f"{role}-1",
                        actor_role=role,
                        action="enroll",
                        method="voice",
                    )
                )
