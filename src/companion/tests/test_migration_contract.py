"""平台域迁移校验：revision 链、离线 DDL、真库 schema。

真库校验用 TEST_DATABASE_URL 控制；未配置则跳过（与 test_health_db 口径一致），
配置后必须真连库，不接受假会话。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import cast

import pytest
import pytest_asyncio
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Index, Table, text
from sqlalchemy.ext.asyncio import AsyncEngine

from companion.config import get_settings
from companion.domain.models import (
    CallRecord,
    CareIdempotencyReceipt,
    DailyReport,
    HealthRecord,
    MedicationPlan,
    MedicationPlanChange,
    PlatformIdempotencyReceipt,
    Preference,
    ReminderInstance,
    Room,
    SimulatedNotification,
    Voiceprint,
    WorkOrder,
)
from companion.infra.db import create_engine

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture(scope="module")
def script() -> ScriptDirectory:
    return ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))


def test_revision_chain_is_single_head(script: ScriptDirectory) -> None:
    """版本链必须是 0001 → … → 0016 → 0017 单 head。"""
    assert script.get_heads() == ["0017_voiceprint_consent_operator_role"]
    assert script.get_revision("0017_voiceprint_consent_operator_role").down_revision == (
        "0016_health_records_source_event"
    )
    assert script.get_revision("0016_health_records_source_event").down_revision == (
        "0015_work_order_unassigned_help"
    )
    assert script.get_revision("0015_work_order_unassigned_help").down_revision == (
        "0014_call_records"
    )
    assert script.get_revision("0002_add_room_no").down_revision == "0001_initial"
    assert script.get_revision("0003_platform_contract").down_revision == "0002_add_room_no"
    rev4 = script.get_revision("0004_platform_legacy_relax")
    assert rev4.down_revision == "0003_platform_contract"
    rev5 = script.get_revision("0005_voiceprint_embedding_optional")
    assert rev5.down_revision == "0004_platform_legacy_relax"
    rev6 = script.get_revision("0006_services_ledger_tables")
    assert rev6.down_revision == "0005_voiceprint_embedding_optional"
    rev7 = script.get_revision("0007_platform_room_status")
    assert rev7.down_revision == "0006_services_ledger_tables"
    rev8 = script.get_revision("0008_care_persistence")
    assert rev8.down_revision == "0007_platform_room_status"
    rev9 = script.get_revision("0009_care_idem_partial_unique")
    assert rev9.down_revision == "0008_care_persistence"
    rev10 = script.get_revision("0010_voiceprint_consent")
    assert rev10.down_revision == "0009_care_idem_partial_unique"
    rev11 = script.get_revision("0011_platform_idem")
    assert rev11.down_revision == "0010_voiceprint_consent"
    rev12 = script.get_revision("0012_daily_reports_facts_fingerprint")
    assert rev12.down_revision == "0011_platform_idem"
    rev13 = script.get_revision("0013_health_records_care_columns")
    assert rev13.down_revision == "0012_daily_reports_facts_fingerprint"
    # ★ alembic 版本列已扩到 64；任何 revision ID 不得超过它，否则真库盖章失败
    assert max(len(rev.revision) for rev in script.walk_revisions()) <= 64


def test_room_status_column_in_orm() -> None:
    """0007 之后 ORM 与迁移同口径：rooms.status 非空、默认 active。"""
    rooms = cast(Table, Room.__table__)
    assert rooms.c.status.nullable is False
    assert rooms.c.status.server_default is not None


def test_care_persistence_models_match_0008() -> None:
    """0008 之后 ORM 与迁移同口径：旧表新列 + 5 张 Care 表与两类幂等键。"""
    wo = cast(Table, WorkOrder.__table__)
    for name in ("source_event_id", "building_id", "detail", "closed_at", "resolution"):
        assert wo.c[name].nullable is True
    assert wo.c["version"].nullable is False
    assert wo.c["version"].server_default is not None
    assert any(c.name == "ck_work_orders_kind" for c in wo.constraints)
    # ★ 0015：身份未定求助工单——长者列可空，设备/房间锚点列可空且带索引
    for name in ("elder_id", "device_id", "room_id"):
        assert wo.c[name].nullable is True
    for idx in ("ix_work_orders_device_id", "ix_work_orders_room_id"):
        assert any(i.name == idx for i in wo.indexes)
    # ★ 0016 E10-D：健康记录来源事件号可空 + 非空值唯一索引
    hr = cast(Table, HealthRecord.__table__)
    assert hr.c["source_event_id"].nullable is True
    assert any(i.name == "uq_health_records_source_event" for i in hr.indexes)

    plan = cast(Table, MedicationPlan.__table__)
    for name in ("medication_label", "schedule_times", "starts_on", "ends_on", "version"):
        assert name in plan.c
    assert plan.c["medication_label"].nullable is False
    assert plan.c["version"].server_default is not None

    for model, table_name in (
        (ReminderInstance, "reminder_instances"),
        (MedicationPlanChange, "medication_plan_changes"),
        (CareIdempotencyReceipt, "care_idempotency_receipts"),
    ):
        assert cast(Table, model.__table__).name == table_name
    idem = cast(Table, CareIdempotencyReceipt.__table__)
    # ★ 0009 修订：两条唯一键是全表 UniqueConstraint → 按 target_id 空否切分的部分索引，
    #   申请/认领审批各走各的去重空间；断言落在 indexes 而非 constraints 上。
    idem_indexes: dict[str, Index] = {str(idx.name): idx for idx in idem.indexes}
    actor = idem_indexes["uq_care_idem_actor_key"]
    target = idem_indexes["uq_care_idem_target_key"]
    assert actor.unique and target.unique
    assert "target_id IS NULL" in str(actor.dialect_options["postgresql"]["where"])
    assert "target_id IS NOT NULL" in str(target.dialect_options["postgresql"]["where"])


def test_voiceprint_embedding_is_nullable_in_orm() -> None:
    """0005 之后 ORM 与迁移同口径：真实声纹向量不写业务库，该列必须可空。"""
    assert Voiceprint.__table__.c.embedding.nullable is True


def test_voiceprint_single_active_row_in_orm() -> None:
    """0010 之后 ORM 与迁移同口径：撤销列可空，有效行唯一靠部分索引。"""
    table = cast(Table, Voiceprint.__table__)
    assert table.c.revoked_at.nullable is True
    index = next(idx for idx in table.indexes if idx.name == "uq_voiceprints_elder_active")
    assert index.unique is True
    # ★ 谓词写死 revoked_at IS NULL：撤销过的历史行不进唯一空间，否则重注册必然冲突
    assert "revoked_at IS NULL" in str(index.dialect_options["postgresql"]["where"])


def test_platform_idempotency_model_matches_0011() -> None:
    """0011 之后 ORM 与迁移同口径：回执表唯一键 + 待擦除标记都在模型里。"""
    table = cast(Table, PlatformIdempotencyReceipt.__table__)
    assert table.name == "platform_idempotency_receipts"
    assert any(c.name == "uq_platform_idem_key" for c in table.constraints)
    assert {c.name for c in table.c} >= {
        "id",
        "operation",
        "actor_id",
        "idempotency_key",
        "request_hash",
        "response",
        "created_at",
    }
    assert any(idx.name == "ix_platform_idem_actor_created" for idx in table.indexes)
    pending = cast(Table, Voiceprint.__table__).c["vector_delete_pending"]
    assert pending.nullable is False
    assert pending.server_default is not None


def test_services_ledger_models_match_frozen_constraints() -> None:
    """0006 三表的键与 CHECK 按成员 5 回签定稿冻结，ORM 侧不能漂移。"""
    prefs = cast(Table, Preference.__table__)
    assert prefs.c.key.nullable is False
    assert any(idx.name == "uq_preferences_active" and idx.unique for idx in prefs.indexes)
    deferred = next(
        fk for fk in prefs.foreign_key_constraints if fk.name == "fk_preferences_superseded_by"
    )
    # ★ 前向引用靠延迟外键放行；RESTRICT 不可延迟，故用 NO ACTION
    assert deferred.deferrable is True
    assert deferred.initially == "DEFERRED"
    assert deferred.ondelete == "NO ACTION"

    reports = cast(Table, DailyReport.__table__)
    assert reports.c.report_version.nullable is True
    assert any(c.name == "uq_daily_reports_elder_date" for c in reports.constraints)

    notifications = cast(Table, SimulatedNotification.__table__)
    assert notifications.c.report_version.nullable is False
    assert any(c.name == "uq_simulated_notifications_target" for c in notifications.constraints)
    assert any(c.name == "ck_simulated_notifications_receipt" for c in notifications.constraints)


def test_offline_ddl_has_platform_tables_and_constraints() -> None:
    """离线生成 SQL：不连库也能确认建表与唯一约束都写进了迁移。"""
    done = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "0002_add_room_no:head", "--sql"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    sql = done.stdout
    # 0014 的索引名没有 _id 后缀，ORM 自动命名会让 Alembic 误报删建。
    calls = cast(Table, CallRecord.__table__)
    for field in ("room", "elder", "staff", "building"):
        name = f"ix_call_records_{field}"
        column = f"{field}_id"
        assert f"CREATE INDEX {name} ON call_records ({column});" in sql
        indexes = [idx for idx in calls.indexes if idx.columns.keys() == [column]]
        assert [(idx.name, idx.unique) for idx in indexes] == [(name, False)]

    for table in (
        "device_bindings",
        "access_bindings",
        "platform_accounts",
        "device_registrations",
        "platform_sessions",
    ):
        assert f"CREATE TABLE {table}" in sql
    assert "uq_device_bindings_room_bed" in sql
    assert "uq_access_bindings_active" in sql
    assert "ck_access_bindings_scope" in sql
    # ★ 旧表只加列：SQL 里应出现 ADD COLUMN，不应出现 DROP COLUMN
    assert "ADD COLUMN version" in sql
    assert "DROP COLUMN" not in sql
    # ★ 0004 放宽 4 处 + 0005 声纹列 1 处 + 0015 工单长者列 1 处 = 6 处 DROP NOT NULL
    #   0016 只加可空列，不放宽约束，计数不变
    assert sql.count("DROP NOT NULL") == 6
    assert "ALTER TABLE voiceprints ALTER COLUMN embedding DROP NOT NULL" in sql
    # ★ 0006 建三张服务域台账表，键约束与延迟外键必须落进 DDL
    for table in ("preferences", "daily_reports", "simulated_notifications"):
        assert f"CREATE TABLE {table}" in sql
    assert "uq_preferences_active" in sql
    assert "WHERE status = 'active'" in sql
    assert "fk_preferences_superseded_by" in sql
    assert "DEFERRABLE INITIALLY DEFERRED" in sql
    assert "uq_daily_reports_elder_date" in sql
    assert "ck_daily_reports_content" in sql
    assert "uq_simulated_notifications_target" in sql
    assert "ck_simulated_notifications_receipt" in sql
    # ★ 0007 只补 rooms.status 一列，非空带默认，不删任何列
    assert "ADD COLUMN status" in sql
    # ★ 0008 Care 持久化：旧表只加列（版本存量 1），E07/E25/幂等表与唯一约束落进 DDL
    for table in (
        "reminder_instances",
        "reminder_call_attempts",
        "care_call_outbox",
        "medication_plan_changes",
        "care_idempotency_receipts",
    ):
        assert f"CREATE TABLE {table}" in sql
    assert "uq_reminder_plan_schedule" in sql
    assert "uq_reminder_attempt_no" in sql
    assert "uq_reminder_attempt_call" in sql
    assert "uq_care_outbox_call" in sql
    assert "uq_work_orders_source" in sql
    assert "uq_care_idem_actor_key" in sql
    assert "uq_care_idem_target_key" in sql
    # ★ 0008 就地修 + 0009 修订：kind CHECK 不校验存量（野值库可升级），
    #   幂等两条唯一键最终形态是按 target_id 空否切分的部分索引
    assert "ck_work_orders_kind CHECK" in sql and "NOT VALID" in sql
    assert (
        "CREATE UNIQUE INDEX uq_care_idem_actor_key ON care_idempotency_receipts "
        "(operation, actor_id, idempotency_key) WHERE target_id IS NULL" in sql
    )
    assert (
        "CREATE UNIQUE INDEX uq_care_idem_target_key ON care_idempotency_receipts "
        "(operation, target_id, actor_id, idempotency_key) WHERE target_id IS NOT NULL" in sql
    )
    assert "ck_medication_plans_version" in sql
    assert "ADD COLUMN version" in sql
    # ★ 0011：platform 域自己一张幂等回执表 + voiceprints 待擦除标记（只加列不删列）
    assert "CREATE TABLE platform_idempotency_receipts" in sql
    assert "uq_platform_idem_key" in sql
    assert "ADD COLUMN vector_delete_pending" in sql
    # ★ 0015：无身份求助工单——长者列放宽可空，补设备/房间锚点与索引
    assert "ALTER TABLE work_orders ALTER COLUMN elder_id DROP NOT NULL" in sql
    assert "ALTER TABLE work_orders ADD COLUMN device_id VARCHAR(64)" in sql
    assert "ALTER TABLE work_orders ADD COLUMN room_id VARCHAR(64)" in sql
    assert "CREATE INDEX ix_work_orders_device_id ON work_orders (device_id)" in sql
    assert "CREATE INDEX ix_work_orders_room_id ON work_orders (room_id)" in sql
    # ★ 0016 E10-D：健康记录来源事件号可空列 + 非空值唯一索引（不加 DROP NOT NULL）
    assert "ALTER TABLE health_records ADD COLUMN source_event_id VARCHAR(64)" in sql
    assert (
        "CREATE UNIQUE INDEX uq_health_records_source_event ON health_records "
        "(source_event_id) WHERE source_event_id IS NOT NULL"
    ) in sql
    # ★ 0017：重建声纹同意审计角色 CHECK，放开 operator（运营端声纹）
    assert (
        "ALTER TABLE voiceprint_consents DROP CONSTRAINT ck_voiceprint_consents_actor_role" in sql
    )
    assert (
        "ALTER TABLE voiceprint_consents ADD CONSTRAINT ck_voiceprint_consents_actor_role "
        "CHECK (actor_role IN ('device', 'staff', 'operator'))"
    ) in sql


def test_0008_kind_check_built_after_building_backfill() -> None:
    """回归（成员三真库取证）：未知旧 type + 唯一楼栋绑定的库能从 0007 升上来。

    NOT VALID 只在建约束瞬间跳过存量校验，PostgreSQL 对之后 UPDATE 触及的行
    仍会检查约束。若 ck_work_orders_kind 建在楼栋回填 UPDATE 之前，野值行一旦
    被回填就触发 23514 并整体回滚到 0007。故离线 DDL 中回填必须排在建约束前；
    顺序反了本测试即失败，CI 必跑、不依赖真库。
    """
    done = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "0007_platform_room_status:head", "--sql"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    sql = done.stdout
    backfill_at = sql.index("SET building_id = b.building_id")
    check_at = sql.index("ALTER TABLE work_orders ADD CONSTRAINT ck_work_orders_kind")
    assert backfill_at < check_at
    # 约束本身仍是 NOT VALID：存量野值放行、新写入受枚举校验
    assert "ck_work_orders_kind CHECK" in sql and "NOT VALID" in sql


@pytest_asyncio.fixture
async def db_engine() -> AsyncGenerator[AsyncEngine, None]:
    if not os.getenv("TEST_DATABASE_URL"):
        pytest.skip("TEST_DATABASE_URL 未配置，跳过真库校验")
    # ★ 用项目自己的异步封装，不混用同步 create_engine
    engine = create_engine(get_settings())
    yield engine
    await engine.dispose()


async def test_database_has_platform_tables(db_engine: AsyncEngine) -> None:
    """真连库：upgrade 之后 5 张平台表与旧表新增列必须都在。"""
    async with db_engine.connect() as conn:
        tables = set(
            (await conn.execute(text("select tablename from pg_tables where schemaname='public'")))
            .scalars()
            .all()
        )
        assert {
            "device_bindings",
            "access_bindings",
            "platform_accounts",
            "device_registrations",
            "platform_sessions",
        } <= tables
        cols = set(
            (
                await conn.execute(
                    text(
                        "select column_name from information_schema.columns "
                        "where table_name='elders'"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {"display_name", "version"} <= cols


async def test_database_unique_constraints(db_engine: AsyncEngine) -> None:
    """真连库：床位唯一与 active 授权 partial unique 必须存在。"""
    async with db_engine.connect() as conn:
        names = set(
            (
                await conn.execute(
                    text(
                        "select conname from pg_constraint where conname in "
                        "('uq_device_bindings_room_bed', 'ck_access_bindings_scope')"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert names == {"uq_device_bindings_room_bed", "ck_access_bindings_scope"}
        idx = (
            await conn.execute(
                text("select indexdef from pg_indexes where indexname='uq_access_bindings_active'")
            )
        ).scalar_one()
        assert "WHERE" in idx and "active" in idx


async def test_database_legacy_columns_relaxed(db_engine: AsyncEngine) -> None:
    """真连库：0004 之后四个阻挡契约写入的旧列必须可空。"""
    async with db_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "select table_name, column_name from information_schema.columns "
                    "where is_nullable = 'YES' and (table_name, column_name) in "
                    "(('devices','room_id'), ('devices','device_jwt'), "
                    "('elders','name'), ('personas','name'))"
                )
            )
        ).all()
        assert len(rows) == 4


async def test_database_voiceprint_embedding_nullable(db_engine: AsyncEngine) -> None:
    """真连库：0005 之后 voiceprints.embedding 可空，真实向量不再落业务库。"""
    async with db_engine.connect() as conn:
        nullable = (
            await conn.execute(
                text(
                    "select is_nullable from information_schema.columns "
                    "where table_name='voiceprints' and column_name='embedding'"
                )
            )
        ).scalar_one()
        assert nullable == "YES"


async def test_database_voiceprint_consent_role_check_allows_operator(
    db_engine: AsyncEngine,
) -> None:
    """真连库：0017 之后声纹同意审计的 actor_role CHECK 放开了 operator。"""
    async with db_engine.connect() as conn:
        definition = (
            await conn.execute(
                text(
                    "select pg_get_constraintdef(oid) from pg_constraint "
                    "where conname='ck_voiceprint_consents_actor_role'"
                )
            )
        ).scalar_one()
        assert "'device'" in definition and "'staff'" in definition and "'operator'" in definition


async def test_database_services_ledger_tables(db_engine: AsyncEngine) -> None:
    """真连库：0006 三表与 active 偏好 partial unique 索引必须存在。"""
    async with db_engine.connect() as conn:
        tables = set(
            (await conn.execute(text("select tablename from pg_tables where schemaname='public'")))
            .scalars()
            .all()
        )
        assert {"preferences", "daily_reports", "simulated_notifications"} <= tables
        idx = (
            await conn.execute(
                text("select indexdef from pg_indexes where indexname='uq_preferences_active'")
            )
        ).scalar_one()
        assert "WHERE" in idx and "active" in idx


async def test_database_room_status_column(db_engine: AsyncEngine) -> None:
    """真连库：0007 之后 rooms.status 非空且默认 active，存量房间视为在用。"""
    async with db_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "select is_nullable, column_default from information_schema.columns "
                    "where table_name='rooms' and column_name='status'"
                )
            )
        ).one()
        assert row[0] == "NO"
        assert "active" in row[1]


async def test_database_care_persistence(db_engine: AsyncEngine) -> None:
    """真连库：0008 之后 Care 的 5 张表、来源/楼栋唯一与存量版本 1 必须都在。"""
    async with db_engine.connect() as conn:
        tables = set(
            (await conn.execute(text("select tablename from pg_tables where schemaname='public'")))
            .scalars()
            .all()
        )
        assert {
            "reminder_instances",
            "reminder_call_attempts",
            "care_call_outbox",
            "medication_plan_changes",
            "care_idempotency_receipts",
        } <= tables
        # 旧表新增列：来源/楼栋可空，版本非空默认 1；计划映射列齐全
        wo_cols: dict[str, str] = dict(
            (
                await conn.execute(
                    text(
                        "select column_name, is_nullable from information_schema.columns "
                        "where table_name='work_orders'"
                    )
                )
            ).all()
        )
        assert wo_cols["source_event_id"] == "YES"
        assert wo_cols["building_id"] == "YES"
        wo_version = (
            await conn.execute(
                text(
                    "select column_default from information_schema.columns "
                    "where table_name='work_orders' and column_name='version'"
                )
            )
        ).scalar_one()
        assert "1" in wo_version
        plan_cols = set(
            (
                await conn.execute(
                    text(
                        "select column_name from information_schema.columns "
                        "where table_name='medication_plans'"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {
            "medication_label",
            "schedule_times",
            "starts_on",
            "ends_on",
            "version",
        } <= plan_cols
        # 来源唯一索引只覆盖非空行；幂等两种口径各自唯一
        src_idx = (
            await conn.execute(
                text("select indexdef from pg_indexes where indexname='uq_work_orders_source'")
            )
        ).scalar_one()
        assert "WHERE" in src_idx and "IS NOT NULL" in src_idx
        # ★ 0009 修订后两条唯一键是部分索引：约束名仍在，但各带 target_id 空否谓词
        idem_idx: dict[str, str] = dict(
            (
                await conn.execute(
                    text(
                        "select indexname, indexdef from pg_indexes where indexname in "
                        "('uq_care_idem_actor_key','uq_care_idem_target_key')"
                    )
                )
            ).all()
        )
        assert set(idem_idx) == {"uq_care_idem_actor_key", "uq_care_idem_target_key"}
        actor_def = idem_idx["uq_care_idem_actor_key"]
        target_def = idem_idx["uq_care_idem_target_key"]
        assert "WHERE" in actor_def and "target_id IS NULL" in actor_def
        assert "WHERE" in target_def and "target_id IS NOT NULL" in target_def
        # kind CHECK 以 NOT VALID 创建：validated 列为 false，存量未知 type 库可升级
        kind_validated = (
            await conn.execute(
                text("select convalidated from pg_constraint where conname='ck_work_orders_kind'")
            )
        ).scalar_one()
        assert kind_validated is False


async def test_database_version_table_wide(db_engine: AsyncEngine) -> None:
    """真连库：alembic_version.version_num 必须 ≥64，装得下最长的 revision ID。"""
    async with db_engine.connect() as conn:
        width = (
            await conn.execute(
                text(
                    "select character_maximum_length from information_schema.columns "
                    "where table_name='alembic_version' and column_name='version_num'"
                )
            )
        ).scalar_one()
        assert width >= 64
