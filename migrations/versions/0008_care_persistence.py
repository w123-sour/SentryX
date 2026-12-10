"""care persistence: E07 提醒/漏服与 E25 用药审批的持久化表

Revision ID: 0008_care_persistence
Revises: 0007_platform_room_status
Create Date: 2026-12-10

成员三 99d271f（Day04 调度/回执/看板）+ SentryX-Care-0008-handoff 提案落库，
由成员一从 0007 统一追加，单 head。0001..0007 已应用不可回改，本迁移只加列、
只建新表，不改名不删列（与 0003/0004 的"对旧写入方向后兼容"同口径）。

两处口径（成员一确认，经成员三交接清单逐条对齐）：

1. 旧工单缺可信来源/楼栋：
   - source_event_id 新建为**可空**列；新写入由契约 OrderIn 强制必填，数据库只对
     非空值建唯一索引 uq_work_orders_source（PostgreSQL 唯一索引天然放行多个 NULL），
     历史行保留 NULL 不臆造来源，待可信回填后再收紧。
   - building_id 新建为**可空**列；迁移阶段用可信关系
     device_bindings.elder_id -> rooms.building_id 回填能唯一定位的行，歧义/无绑定
     的历史行留 NULL，由查询权限收敛（NULL 楼栋不匹配任何 staff 的 building 授权），
     待可信回填后再收紧 NOT NULL。
   - kind 不新建列：契约 kind 与旧 type 共用一列，存量 type 值按 Care 取值域翻译
     （missed_medication -> missed_dose、sensitive_alert -> sensitive_event，其余原样），
     加 CHECK 只约束已识别的枚举值，未知旧值仍可读——故 CHECK 以 NOT VALID 方式创建，
     不校验存量行（有未知 type 的库升级不会被卡住），新写入/更新仍受枚举约束。
   - elder_id 保持 NOT NULL（旧工单均有长者）；身份未确认的 help_request 走
     source_event_id = turn_id、elder_id 暂用占位长者的路径，不放宽外键，避免无主工单；
     真要落无长者工单需成员三在仓储层用可信占位并另行评审，不在本迁移放宽。

2. 旧用药计划映射 + 存量版本：
   - medication_label 由 drug_name 回填（药名即标签，原列保留不删）；
   - schedule_times 由 schedule->'times' 回填为 JSONB 数组（原 schedule 列保留）；
   - starts_on / ends_on 由 start_date / end_date 回填（原列保留）；
   - status 新建 NOT NULL default 'active' + CHECK in ('active','inactive')，存量视为在用；
   - version **存量一律初始化为 1**（server_default='1' + CHECK >= 1），
     与 E25 base_plan_version 从 1 起、care.day01.json 的 plan_version=1 期望一致。
   - dose 契约 Care Plan 未收纳，保留原列作历史，不映射、不删除。

瞬时字段一律 TIMESTAMPTZ；业务日期用 DATE。E07 的 T+15 由 scheduled_at 推导，
不落死时间列。downgrade 逆序删新表/新列，旧列数据原样保留。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0008_care_persistence"
down_revision = "0007_platform_room_status"
branch_labels = None
depends_on = None

_TS = sa.DateTime(timezone=True)


def upgrade() -> None:
    # ------------------------------------------------------------------
    # 1) work_orders 扩展：来源/楼栋/详情/关闭/版本可空，kind 复用 type
    # ------------------------------------------------------------------
    op.add_column("work_orders", sa.Column("source_event_id", sa.String(64), nullable=True))
    op.add_column("work_orders", sa.Column("building_id", sa.String(64), nullable=True))
    op.add_column("work_orders", sa.Column("detail", sa.Text, nullable=True))
    op.add_column("work_orders", sa.Column("closed_at", _TS, nullable=True))
    op.add_column("work_orders", sa.Column("resolution", sa.Text, nullable=True))
    op.add_column(
        "work_orders",
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    )

    # 只翻译已识别的旧 type；未知旧值原样保留，避免历史数据被覆盖
    op.execute(
        "UPDATE work_orders SET type = CASE type "
        "WHEN 'missed_medication' THEN 'missed_dose' "
        "WHEN 'sensitive_alert' THEN 'sensitive_event' "
        "ELSE type END"
    )
    op.create_check_constraint("ck_work_orders_version", "work_orders", "version >= 1")
    # 只对非空来源唯一；NULL 是"来源未知"的历史行，不参与唯一判定
    op.create_index(
        "uq_work_orders_source",
        "work_orders",
        ["source_event_id"],
        unique=True,
        postgresql_where=sa.text("source_event_id IS NOT NULL"),
    )
    op.create_index("ix_work_orders_building_status", "work_orders", ["building_id", "status"])

    # 可信关系回填楼栋：仅当该长者只落在一个楼栋时才回填，歧义行留 NULL
    op.execute(
        """
        UPDATE work_orders AS wo
        SET building_id = b.building_id
        FROM (
            SELECT db.elder_id, MIN(r.building_id) AS building_id
            FROM device_bindings AS db
            JOIN rooms AS r ON r.room_id = db.room_id
            WHERE db.elder_id IS NOT NULL AND r.building_id IS NOT NULL
            GROUP BY db.elder_id
            HAVING COUNT(DISTINCT r.building_id) = 1
        ) AS b
        WHERE wo.elder_id = b.elder_id AND wo.building_id IS NULL
        """
    )
    # ★ 顺序硬约束（成员三真库验证）：ck_work_orders_kind 必须最后建。
    #   即便 NOT VALID 跳过存量校验，PostgreSQL 对后续 UPDATE 触及的行仍会检查约束；
    #   若在本条楼栋回填之前建约束，"未知旧 type + 可唯一定位楼栋"的行会在 UPDATE 时
    #   触发 23514 并整体回滚到 0007。放在回填之后则：回填 UPDATE 时约束尚不存在，
    #   最后建 NOT VALID 约束放行存量野值、新写入仍受枚举校验。
    op.execute(
        "ALTER TABLE work_orders ADD CONSTRAINT ck_work_orders_kind "
        "CHECK (type IN "
        "('missed_dose','sensitive_event','health_alert','help_request','identity_verify')) "
        "NOT VALID"
    )

    # ------------------------------------------------------------------
    # 2) medication_plans 扩展：Care 契约字段 + 存量版本 1
    # ------------------------------------------------------------------
    op.add_column("medication_plans", sa.Column("medication_label", sa.String(128), nullable=True))
    op.add_column("medication_plans", sa.Column("schedule_times", JSONB, nullable=True))
    op.add_column("medication_plans", sa.Column("starts_on", sa.Date, nullable=True))
    op.add_column("medication_plans", sa.Column("ends_on", sa.Date, nullable=True))
    op.add_column(
        "medication_plans",
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
    )
    op.add_column(
        "medication_plans",
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    )

    op.execute(
        """
        UPDATE medication_plans
        SET medication_label = drug_name,
            starts_on = start_date,
            ends_on = end_date,
            schedule_times = COALESCE(schedule::jsonb -> 'times', '[]'::jsonb)
        """
    )
    # 存量药名/日期均来自 NOT NULL 或可空旧列；回填后 label 收紧非空，日期保持可空
    op.execute(
        "UPDATE medication_plans SET medication_label = '(未命名)' WHERE medication_label IS NULL"
    )
    op.alter_column(
        "medication_plans",
        "medication_label",
        existing_type=sa.String(128),
        nullable=False,
    )
    op.create_check_constraint(
        "ck_medication_plans_status", "medication_plans", "status IN ('active','inactive')"
    )
    op.create_check_constraint("ck_medication_plans_version", "medication_plans", "version >= 1")

    # ------------------------------------------------------------------
    # 3) E07 新表：提醒实例 / 呼叫尝试 / Outbox
    # ------------------------------------------------------------------
    op.create_table(
        "reminder_instances",
        sa.Column("reminder_id", sa.String(64), primary_key=True),
        sa.Column(
            "plan_id", sa.String(64), sa.ForeignKey("medication_plans.plan_id"), nullable=False
        ),
        sa.Column("elder_id", sa.String(64), sa.ForeignKey("elders.elder_id"), nullable=False),
        sa.Column("scheduled_at", _TS, nullable=False),
        sa.Column("plan_version", sa.Integer, nullable=False),
        sa.Column("plan_snapshot", JSONB, nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("last_outcome", sa.String(16), nullable=True),
        sa.Column("updated_at", _TS, nullable=False),
        sa.UniqueConstraint("plan_id", "scheduled_at", name="uq_reminder_plan_schedule"),
        sa.CheckConstraint(
            "state IN ('waiting','confirmed','escalated')", name="ck_reminder_instance_state"
        ),
        sa.CheckConstraint(
            "last_outcome IS NULL OR last_outcome IN ('confirmed','not_taken','refused','unclear')",
            name="ck_reminder_instance_outcome",
        ),
        sa.CheckConstraint("plan_version >= 1", name="ck_reminder_instance_version"),
    )
    # 跨业务日扫描 waiting：scheduled_at 以 UTC 瞬时存储
    op.create_index(
        "ix_reminder_instances_waiting_due",
        "reminder_instances",
        ["state", "scheduled_at"],
    )

    op.create_table(
        "reminder_call_attempts",
        sa.Column(
            "reminder_id",
            sa.String(64),
            sa.ForeignKey("reminder_instances.reminder_id"),
            nullable=False,
        ),
        sa.Column("attempt_no", sa.Integer, nullable=False),
        sa.Column("call_id", sa.String(64), nullable=False),
        sa.Column("due_at", _TS, nullable=False),
        sa.Column("expires_at", _TS, nullable=False),
        sa.Column("delivery_event_id", sa.String(64), nullable=True),
        sa.Column("delivery_status", sa.String(16), nullable=True),
        sa.Column("delivery_occurred_at", _TS, nullable=True),
        sa.Column("delivery_reason", sa.String(32), nullable=True),
        sa.UniqueConstraint("reminder_id", "attempt_no", name="uq_reminder_attempt_no"),
        sa.UniqueConstraint("call_id", name="uq_reminder_attempt_call"),
        sa.CheckConstraint("attempt_no BETWEEN 1 AND 3", name="ck_reminder_attempt_no"),
        sa.CheckConstraint(
            "delivery_status IS NULL OR delivery_status IN "
            "('delivered','accepted','declined','offline','expired','failed')",
            name="ck_reminder_attempt_status",
        ),
        sa.CheckConstraint(
            "delivery_reason IS NULL OR delivery_reason IN "
            "('device_offline','user_declined','expired','timeout','transport_error')",
            name="ck_reminder_attempt_reason",
        ),
    )

    op.create_table(
        "care_call_outbox",
        sa.Column("event_id", sa.String(64), primary_key=True),
        sa.Column(
            "call_id",
            sa.String(64),
            sa.ForeignKey("reminder_call_attempts.call_id"),
            nullable=False,
        ),
        sa.Column("event_body", JSONB, nullable=False),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.Column("published_at", _TS, nullable=True),
        sa.UniqueConstraint("call_id", name="uq_care_outbox_call"),
    )

    # ------------------------------------------------------------------
    # 4) E25 新表：用药变更申请
    # ------------------------------------------------------------------
    op.create_table(
        "medication_plan_changes",
        sa.Column("change_id", sa.String(64), primary_key=True),
        sa.Column(
            "plan_id", sa.String(64), sa.ForeignKey("medication_plans.plan_id"), nullable=False
        ),
        sa.Column("elder_id", sa.String(64), sa.ForeignKey("elders.elder_id"), nullable=False),
        sa.Column("requested_by", sa.String(64), nullable=False),
        sa.Column("base_plan_version", sa.Integer, nullable=False),
        sa.Column("changes", JSONB, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("requested_at", _TS, nullable=False),
        sa.Column("reviewed_by", sa.String(64), nullable=True),
        sa.Column("reviewed_at", _TS, nullable=True),
        sa.Column("review_note", sa.Text, nullable=True),
        sa.CheckConstraint("base_plan_version >= 1", name="ck_plan_change_base_version"),
        sa.CheckConstraint(
            "status IN ('pending','approved','rejected')", name="ck_plan_change_status"
        ),
    )
    op.create_index("ix_plan_changes_plan", "medication_plan_changes", ["plan_id"])
    op.create_index(
        "ix_plan_changes_elder_status", "medication_plan_changes", ["elder_id", "status"]
    )

    # ------------------------------------------------------------------
    # 5) 写操作幂等回执：平台无通用表，Care 独立建表
    # ------------------------------------------------------------------
    op.create_table(
        "care_idempotency_receipts",
        sa.Column("receipt_id", sa.String(64), primary_key=True),
        sa.Column("operation", sa.String(64), nullable=False),
        # target_id 可空：变更申请沿用 (operation, actor_id, key)，plan_id 属请求内容
        sa.Column("target_id", sa.String(64), nullable=True),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("response", JSONB, nullable=False),
        sa.Column("created_at", _TS, nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint(
            "operation", "actor_id", "idempotency_key", name="uq_care_idem_actor_key"
        ),
        sa.UniqueConstraint(
            "operation", "target_id", "actor_id", "idempotency_key", name="uq_care_idem_target_key"
        ),
    )


def downgrade() -> None:
    op.drop_table("care_idempotency_receipts")
    op.drop_index("ix_plan_changes_elder_status", table_name="medication_plan_changes")
    op.drop_index("ix_plan_changes_plan", table_name="medication_plan_changes")
    op.drop_table("medication_plan_changes")
    op.drop_table("care_call_outbox")
    op.drop_table("reminder_call_attempts")
    op.drop_index("ix_reminder_instances_waiting_due", table_name="reminder_instances")
    op.drop_table("reminder_instances")

    op.drop_constraint("ck_medication_plans_version", "medication_plans", type_="check")
    op.drop_constraint("ck_medication_plans_status", "medication_plans", type_="check")
    # 收紧过的 label 先放宽，删列前不做数据清理：本迁移写入的都是回填值，删除即丢弃
    op.alter_column(
        "medication_plans",
        "medication_label",
        existing_type=sa.String(128),
        nullable=True,
    )
    for column in (
        "version",
        "status",
        "ends_on",
        "starts_on",
        "schedule_times",
        "medication_label",
    ):
        op.drop_column("medication_plans", column)

    op.drop_index("ix_work_orders_building_status", table_name="work_orders")
    op.drop_index("uq_work_orders_source", table_name="work_orders")
    op.drop_constraint("ck_work_orders_version", "work_orders", type_="check")
    op.drop_constraint("ck_work_orders_kind", "work_orders", type_="check")
    for column in (
        "version",
        "resolution",
        "closed_at",
        "detail",
        "building_id",
        "source_event_id",
    ):
        op.drop_column("work_orders", column)
