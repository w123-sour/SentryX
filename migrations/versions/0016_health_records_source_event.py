"""E10-D 统一来源事件标识：health_records 加 source_event_id

Revision ID: 0016_health_records_source_event
Revises: 0015_work_order_unassigned_help
Create Date: 2026-12-15

成员 3 于 2026-12-15 正式裁决 E10-D：health_records 与 HealthIn/HealthRecord
统一加 source_event_id: Id | None = None，作为话语/调度健康落档的来源事件号。
来源规则：语音用服务端核验的 turn_id、调度外呼用该次的 call_id、漏服升级沿用
reminder_id、无上下文手动采集留 NULL 回退 health_{record_id}。

与 work_orders.source_event_id 同口径（0008 的 uq_work_orders_source）：
- 列可空（存量行与手动采集无来源），String(64)，兼容历史记录；
- 非空值唯一索引 uq_health_records_source_event，防同一来源事件重复落档；
- 只加列 + 索引，不删列不改名，downgrade 直接 drop，无数据守卫需要
  （新增可空列，回滚只是丢弃 0016 写入的值）。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016_health_records_source_event"
down_revision = "0015_work_order_unassigned_help"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ★ 可空列：存量行自动填 NULL，不需要回填，也不臆造来源
    op.add_column("health_records", sa.Column("source_event_id", sa.String(64), nullable=True))
    # ★ 部分唯一索引：只对非 NULL 值去重，手动采集(NULL)不受约束，可多条
    op.create_index(
        "uq_health_records_source_event",
        "health_records",
        ["source_event_id"],
        unique=True,
        postgresql_where=sa.text("source_event_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_health_records_source_event", table_name="health_records")
    op.drop_column("health_records", "source_event_id")
