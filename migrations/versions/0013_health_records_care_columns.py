"""health_records 补 Care 契约列（Day06 健康采集结构化落档）

Revision ID: 0013_health_records_care_columns
Revises: 0012_daily_reports_facts_fingerprint
Create Date: 2026-12-11

背景：0008 只把 0001 的旧 health_records（bp/sleep/mood/chief_complaint）接进了
Care 契约的读路径，但契约 `HealthRecord` 要的 `systolic/diastolic/sleep_hours/
source/grade/review_state/missing_fields/matched_rules` 与 `HealthReview` 定位用的
`thread_id` 在库里一个都没有 —— `record_health`/`list_health_records`/
`review_health` 三个操作因此无法落真库（生产 503）。

本 revision 只加列、加索引，不改旧列：
- 新列全部带 server_default，存量行自动回填，不解析旧 `bp` 文本猜数值（不臆造）
- 三个枚举列 + 两个下限 CHECK 以 `NOT VALID` 创建：放行存量行，新写入仍受校验
- `uq_health_records_pending_thread` 保证"一个会话至多一条待处理事项"，
  `review_health` 按 thread_id 定位时不会出现歧义
- 旧列由写入侧同步维护（`bp='{systolic}/{diastolic}'`、`sleep=sleep_hours`），
  读旧列的报表/看板不受影响

注意：`source` 目前只允许 `self_report`（契约 Literal 同口径）。将来新增来源
（如 device_measured）必须新开 revision 重建该 CHECK，不要就地改历史迁移。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0013_health_records_care_columns"
down_revision = "0012_daily_reports_facts_fingerprint"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) 契约列：可空项留 NULL，枚举项带默认值回填存量行
    op.add_column("health_records", sa.Column("thread_id", sa.String(128), nullable=True))
    op.add_column("health_records", sa.Column("systolic", sa.Integer(), nullable=True))
    op.add_column("health_records", sa.Column("diastolic", sa.Integer(), nullable=True))
    op.add_column("health_records", sa.Column("sleep_hours", sa.Float(), nullable=True))
    op.add_column(
        "health_records",
        sa.Column("source", sa.String(16), nullable=False, server_default="self_report"),
    )
    op.add_column(
        "health_records",
        sa.Column("grade", sa.String(16), nullable=False, server_default="undetermined"),
    )
    op.add_column(
        "health_records",
        sa.Column("review_state", sa.String(16), nullable=False, server_default="none"),
    )
    op.add_column(
        "health_records",
        sa.Column("missing_fields", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column(
        "health_records",
        sa.Column("matched_rules", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )

    # 2) CHECK 全部 NOT VALID：存量行不校验，新写入仍受约束
    for name, expression in (
        ("ck_health_records_systolic", "systolic > 0"),
        ("ck_health_records_diastolic", "diastolic > 0"),
        ("ck_health_records_sleep_hours", "sleep_hours BETWEEN 0 AND 24"),
        ("ck_health_records_source", "source IN ('self_report')"),
        (
            "ck_health_records_grade",
            "grade IN ('green','yellow','red','undetermined')",
        ),
        (
            "ck_health_records_review_state",
            "review_state IN ('none','pending_staff','pending_doctor','resolved')",
        ),
    ):
        op.execute(
            f"ALTER TABLE health_records ADD CONSTRAINT {name} CHECK ({expression}) NOT VALID"
        )

    # 3) 索引：按长者取时间线倒序；一个会话至多一条待处理事项
    op.create_index(
        "ix_health_records_elder_recorded",
        "health_records",
        ["elder_id", sa.text("recorded_at DESC")],
    )
    op.create_index(
        "uq_health_records_pending_thread",
        "health_records",
        ["thread_id"],
        unique=True,
        postgresql_where=sa.text(
            "thread_id IS NOT NULL AND review_state IN ('pending_staff','pending_doctor')"
        ),
    )


def downgrade() -> None:
    op.drop_index("uq_health_records_pending_thread", table_name="health_records")
    op.drop_index("ix_health_records_elder_recorded", table_name="health_records")
    for name in (
        "ck_health_records_review_state",
        "ck_health_records_grade",
        "ck_health_records_source",
        "ck_health_records_sleep_hours",
        "ck_health_records_diastolic",
        "ck_health_records_systolic",
    ):
        op.execute(f"ALTER TABLE health_records DROP CONSTRAINT {name}")
    for column in (
        "matched_rules",
        "missing_fields",
        "review_state",
        "grade",
        "source",
        "sleep_hours",
        "diastolic",
        "systolic",
        "thread_id",
    ):
        op.drop_column("health_records", column)
