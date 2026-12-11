"""platform legacy relax: 放宽旧表与契约冲突的 NOT NULL 约束

Revision ID: 0004_platform_legacy_relax
Revises: 0003_platform_contract
Create Date: 2026-12-08

0003 只加列建表；本迁移把阻挡契约形态写入的旧列放宽为可空：
devices.room_id / device_jwt（契约允许未绑定设备，凭证走 device_registrations），
elders.name / personas.name（契约用 display_name，旧列 64 字符装不下 128）。
只放宽不删列，对旧写入方向后兼容；downgrade 恢复 NOT NULL 前需先清理或回填 NULL 行。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004_platform_legacy_relax"
down_revision = "0003_platform_contract"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ★ 契约允许「先建设备后绑定」：room_id 不能再被 NOT NULL + 外键挡住插入
    op.alter_column("devices", "room_id", existing_type=sa.String(64), nullable=True)
    # ★ 新契约设备凭证走 device_registrations；旧 jwt 列没有合法值可填，不留伪造凭证
    op.alter_column("devices", "device_jwt", existing_type=sa.String(512), nullable=True)
    # ★ 契约用 display_name（128 字符）；镜像写旧 name（64 字符）会溢出，放宽后只写新列
    op.alter_column("elders", "name", existing_type=sa.String(64), nullable=True)
    op.alter_column("personas", "name", existing_type=sa.String(64), nullable=True)


# ★ 守卫列：downgrade 要把这四列恢复 NOT NULL，任一有 NULL 行 PG 都会硬失败并停在半路。
_GUARD_COLUMNS = (
    ("devices", "room_id"),
    ("devices", "device_jwt"),
    ("elders", "name"),
    ("personas", "name"),
)


def assert_no_nulls(conn: sa.Connection) -> None:
    """★ 可单测的守卫纯逻辑：有 NULL 就带表名/数量报错，绝不吞。

    抽成函数是为了不依赖真库也能验证——测试传一个假 conn 即可。
    """
    for table, column in _GUARD_COLUMNS:
        count = conn.execute(
            sa.text(f"SELECT count(*) FROM {table} WHERE {column} IS NULL")
        ).scalar_one()
        if count:
            raise RuntimeError(
                f"downgrade blocked: {table}.{column} has {count} NULL rows; "
                "clean or backfill before reverting 0004"
            )


def downgrade() -> None:
    # ★ 恢复 NOT NULL 的前提：这四列无 NULL（先清理或回填仅契约行），否则 PG 会拒绝。
    #   离线 --sql 模式没有活动连接，守卫交给 scripts/check_downgrade_guards.py 只读取证。
    if not op.get_context().as_sql:
        assert_no_nulls(op.get_bind())
    op.alter_column("personas", "name", existing_type=sa.String(64), nullable=False)
    op.alter_column("elders", "name", existing_type=sa.String(64), nullable=False)
    op.alter_column("devices", "device_jwt", existing_type=sa.String(512), nullable=False)
    op.alter_column("devices", "room_id", existing_type=sa.String(64), nullable=False)
