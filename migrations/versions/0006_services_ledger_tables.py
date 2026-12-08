"""services ledger tables: 偏好更正、日报内容与模拟推送三表

Revision ID: 0006_services_ledger_tables
Revises: 0005_voiceprint_embedding_optional
Create Date: 2026-12-08

成员 5 的 Day01 提案（2026-12-08 回签定稿）落库：

- preferences：低敏偏好。partial unique `uq_preferences_active` 只覆盖 active 行；
  更正时"先改旧（一条 UPDATE 同时写 status 与 superseded_by）→ 插新"，靠延迟外键
  `fk_preferences_superseded_by`（DEFERRABLE INITIALLY DEFERRED）放行前向引用。
- daily_reports：内容表，按 (elder_id, business_date) 二元唯一，版本在行内递增；
  成对 CHECK 与 `services/api.py::DailyReport.check_status` 一一对应。
- simulated_notifications：推送事实表，按 (elder_id, business_date, report_version, channel)
  四元组唯一；三态与回执、错误码成对 CHECK，无真实回执不得置 simulated_sent。

主键均为 VARCHAR(64)、由应用侧生成；三表统一带 created_at / updated_at 服务端默认。
downgrade 逆序删除，先删索引再删表（与 0003/0004 风格一致）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_services_ledger_tables"
down_revision = "0005_voiceprint_embedding_optional"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "preferences",
        sa.Column("preference_id", sa.String(64), primary_key=True),
        sa.Column("elder_id", sa.String(64), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("value", sa.Text, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="active"),
        sa.Column("source_event_id", sa.String(64)),
        sa.Column("superseded_by", sa.String(64)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["elder_id"],
            ["elders.elder_id"],
            name="fk_preferences_elder_id",
            ondelete="RESTRICT",
        ),
        # ★ 自引用用 NO ACTION + 延迟：RESTRICT 不可延迟，救不了"先改旧再插新"
        sa.ForeignKeyConstraint(
            ["superseded_by"],
            ["preferences.preference_id"],
            name="fk_preferences_superseded_by",
            deferrable=True,
            initially="DEFERRED",
            ondelete="NO ACTION",
        ),
        sa.CheckConstraint("status IN ('active', 'superseded')", name="ck_preferences_status"),
        sa.CheckConstraint(
            "status <> 'superseded' OR superseded_by IS NOT NULL",
            name="ck_preferences_superseded_link",
        ),
    )
    op.create_index("ix_preferences_elder_id", "preferences", ["elder_id"])
    # ★ 同一长者同一 key 只能一条 active：PG 不支持带 WHERE 的 UNIQUE 约束，只能用索引
    op.create_index(
        "uq_preferences_active",
        "preferences",
        ["elder_id", "key"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "daily_reports",
        sa.Column("report_id", sa.String(64), primary_key=True),
        sa.Column("elder_id", sa.String(64), nullable=False),
        sa.Column("business_date", sa.Date, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("summary", sa.Text),
        sa.Column("audio_url", sa.String(512)),
        sa.Column("report_version", sa.Integer),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["elder_id"],
            ["elders.elder_id"],
            name="fk_daily_reports_elder_id",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("elder_id", "business_date", name="uq_daily_reports_elder_date"),
        sa.CheckConstraint("status IN ('ready', 'empty')", name="ck_daily_reports_status"),
        # ★ 与 Pydantic 的 check_status 同一条规则，空态不许带内容或版本
        sa.CheckConstraint(
            "(status = 'empty' AND summary IS NULL AND audio_url IS NULL "
            "AND report_version IS NULL) OR (status = 'ready' AND summary IS NOT NULL "
            "AND report_version >= 1)",
            name="ck_daily_reports_content",
        ),
    )

    op.create_table(
        "simulated_notifications",
        sa.Column("notification_id", sa.String(64), primary_key=True),
        sa.Column("elder_id", sa.String(64), nullable=False),
        sa.Column("business_date", sa.Date, nullable=False),
        sa.Column("report_version", sa.Integer, nullable=False),
        sa.Column("channel", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("error_code", sa.String(32)),
        sa.Column("receipt_ref", sa.String(128)),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["elder_id"],
            ["elders.elder_id"],
            name="fk_simulated_notifications_elder_id",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "elder_id",
            "business_date",
            "report_version",
            "channel",
            name="uq_simulated_notifications_target",
        ),
        sa.CheckConstraint("report_version >= 1", name="ck_simulated_notifications_version"),
        sa.CheckConstraint(
            "channel IN ('official_account', 'sms', 'app')",
            name="ck_simulated_notifications_channel",
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'simulated_sent', 'failed')",
            name="ck_simulated_notifications_status",
        ),
        sa.CheckConstraint(
            "error_code IS NULL OR error_code IN ('channel_unavailable', "
            "'recipient_unreachable', 'rate_limited', 'template_mismatch', 'unknown')",
            name="ck_simulated_notifications_error_code",
        ),
        sa.CheckConstraint(
            "(status = 'queued' AND receipt_ref IS NULL AND sent_at IS NULL "
            "AND error_code IS NULL) OR (status = 'simulated_sent' AND receipt_ref IS NOT NULL "
            "AND sent_at IS NOT NULL AND error_code IS NULL) OR (status = 'failed' "
            "AND error_code IS NOT NULL AND sent_at IS NULL AND receipt_ref IS NULL)",
            name="ck_simulated_notifications_receipt",
        ),
    )


def downgrade() -> None:
    op.drop_table("simulated_notifications")
    op.drop_table("daily_reports")
    op.drop_index("uq_preferences_active", table_name="preferences")
    op.drop_index("ix_preferences_elder_id", table_name="preferences")
    op.drop_table("preferences")
