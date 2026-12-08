"""platform contract tables: 平台域账号/权限/绑定兼容迁移

Revision ID: 0003_platform_contract
Revises: 0002_add_room_no
Create Date: 2026-12-08

旧 14 张业务表全部保留，只加列不删列、不改名；新增 5 张平台域表与唯一约束。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0003_platform_contract"
down_revision = "0002_add_room_no"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ---- 旧表加列（server_default 让已有行自动补 1，不用回头 UPDATE）----
    op.add_column(
        "elders", sa.Column("display_name", sa.String(128), nullable=True)
    )
    op.add_column(
        "elders",
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    )
    # ★ 0002 已加 room_no，这里只补契约 DTO 需要的 3 列，不重复加
    op.add_column(
        "rooms", sa.Column("building_id", sa.String(64), nullable=True)
    )
    op.add_column(
        "rooms", sa.Column("room_label", sa.String(128), nullable=True)
    )
    op.add_column(
        "rooms",
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    )
    op.add_column(
        "devices", sa.Column("label", sa.String(128), nullable=True)
    )
    op.add_column(
        "devices",
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    )
    op.add_column(
        "personas", sa.Column("display_name", sa.String(128), nullable=True)
    )
    op.add_column(
        "personas", sa.Column("vrm_ref", sa.String(128), nullable=True)
    )
    op.add_column(
        "personas", sa.Column("voice_ref", sa.String(128), nullable=True)
    )
    op.add_column(
        "personas", sa.Column("status", sa.String(20), nullable=False, server_default="active")
    )
    op.add_column(
        "personas",
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
    )

    # ---- 新表 1：设备绑定（换绑版本放在这里，devices 表保留旧列作历史）----
    op.create_table(
        "device_bindings",
        sa.Column("device_id", sa.String(64), sa.ForeignKey("devices.device_id"), primary_key=True),
        sa.Column("room_id", sa.String(64), sa.ForeignKey("rooms.room_id"), nullable=False),
        sa.Column("bed_no", sa.Integer, nullable=False),
        sa.Column("elder_id", sa.String(64), sa.ForeignKey("elders.elder_id"), nullable=True),
        sa.Column(
            "binding_version", sa.Integer, nullable=False, server_default="1"
        ),
        sa.UniqueConstraint("room_id", "bed_no", name="uq_device_bindings_room_bed"),
    )
    op.create_index("ix_device_bindings_elder_id", "device_bindings", ["elder_id"])

    # ---- 新表 2：授权关系（护工按楼栋，医生/家属按长者，不能混填）----
    op.create_table(
        "access_bindings",
        sa.Column("binding_id", sa.String(64), primary_key=True),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("building_id", sa.String(64), nullable=True),
        sa.Column("elder_id", sa.String(64), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
        sa.Column("version", sa.Integer, nullable=False, server_default="1"),
        sa.CheckConstraint(
            "role IN ('staff', 'doctor', 'family')", name="ck_access_bindings_role"
        ),
        sa.CheckConstraint(
            "(role = 'staff' AND building_id IS NOT NULL AND elder_id IS NULL) OR "
            "(role IN ('doctor', 'family') AND elder_id IS NOT NULL AND building_id IS NULL)",
            name="ck_access_bindings_scope",
        ),
    )
    op.create_index("ix_access_bindings_actor_id", "access_bindings", ["actor_id"])
    # ★ partial unique：只约束 active 行，撤销后能重新授权同一关系
    op.create_index(
        "uq_access_bindings_active",
        "access_bindings",
        ["actor_id", "role", "building_id", "elder_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    # ---- 新表 3：人员账号（5 角色，密码只作教学种子）----
    op.create_table(
        "platform_accounts",
        sa.Column("actor_id", sa.String(64), primary_key=True),
        sa.Column("password", sa.String(256), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        sa.CheckConstraint(
            "role IN ('device', 'staff', 'doctor', 'family', 'operator')",
            name="ck_platform_accounts_role",
        ),
    )

    # ---- 新表 4：设备登记凭证 ----
    op.create_table(
        "device_registrations",
        sa.Column(
            "device_id", sa.String(64), sa.ForeignKey("devices.device_id"), primary_key=True
        ),
        sa.Column("registration_token", sa.String(256), nullable=False),
    )

    # ---- 新表 5：会话（binding_version 用于换绑踢旧会话）----
    op.create_table(
        "platform_sessions",
        sa.Column("token", sa.String(256), primary_key=True),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("device_id", sa.String(64), nullable=True),
        sa.Column("room_id", sa.String(64), nullable=True),
        sa.Column("elder_id", sa.String(64), nullable=True),
        sa.Column("binding_version", sa.Integer, nullable=True),
        sa.Column("identity_mode", sa.String(20), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_platform_sessions_expires_at", "platform_sessions", ["expires_at"])


def downgrade() -> None:
    # 逆序：先删新表，再删旧表的加列
    op.drop_index("ix_platform_sessions_expires_at", table_name="platform_sessions")
    op.drop_table("platform_sessions")
    op.drop_table("device_registrations")
    op.drop_table("platform_accounts")
    op.drop_index("uq_access_bindings_active", table_name="access_bindings")
    op.drop_index("ix_access_bindings_actor_id", table_name="access_bindings")
    op.drop_table("access_bindings")
    op.drop_index("ix_device_bindings_elder_id", table_name="device_bindings")
    op.drop_table("device_bindings")

    op.drop_column("personas", "version")
    op.drop_column("personas", "status")
    op.drop_column("personas", "voice_ref")
    op.drop_column("personas", "vrm_ref")
    op.drop_column("personas", "display_name")
    op.drop_column("devices", "version")
    op.drop_column("devices", "label")
    op.drop_column("rooms", "version")
    op.drop_column("rooms", "room_label")
    op.drop_column("rooms", "building_id")
    op.drop_column("elders", "version")
    op.drop_column("elders", "display_name")
