"""真人通话（长者↔护工）元数据表

Revision ID: 0014_call_records
Revises: 0013_health_records_care_columns
Create Date: 2026-12-14

只存通话事实（call_id/room_id/长者/护工/楼栋/起止/时长/状态），不存任何音频。
紧急帮助按钮触发的真人通话用本表落档，与提醒外呼的 reminder_call_attempts 分开：
提醒是系统单向外呼，真人是双向桥接，两者语义不同，不共用表。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0014_call_records"
down_revision = "0013_health_records_care_columns"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "call_records",
        sa.Column("call_id", sa.String(64), primary_key=True),
        sa.Column("room_id", sa.String(64), nullable=False),
        sa.Column(
            "elder_id",
            sa.String(64),
            sa.ForeignKey("elders.elder_id"),
            nullable=False,
        ),
        sa.Column("staff_id", sa.String(64), nullable=False),
        sa.Column("building_id", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="ringing"),
        sa.Column("end_reason", sa.String(32), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("connected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "status IN ('ringing','accepted','declined','busy','no_answer','connected','ended')",
            name="ck_call_record_status",
        ),
    )
    for name, cols in (
        ("ix_call_records_room", ["room_id"]),
        ("ix_call_records_elder", ["elder_id"]),
        ("ix_call_records_staff", ["staff_id"]),
        ("ix_call_records_building", ["building_id"]),
    ):
        op.create_index(name, "call_records", cols)


def downgrade() -> None:
    for name in (
        "ix_call_records_building",
        "ix_call_records_staff",
        "ix_call_records_elder",
        "ix_call_records_room",
    ):
        op.drop_index(name, table_name="call_records")
    op.drop_table("call_records")
