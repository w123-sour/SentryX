"""无身份求助工单：放宽 work_orders.elder_id，补设备/房间锚点

Revision ID: 0015_work_order_unassigned_help
Revises: 0014_call_records
Create Date: 2026-12-15

成员 3 Day08 E10-C 缺口：身份未定设备按呼叫键求助时，服务端拿不到可信
elder_id，而 work_orders.elder_id 自 0001 起 NOT NULL，建单直接 403，
PRD 却要求「保留通用求助入口、只记房间与设备、不猜长者身份」。

成员 1 裁决（2026-12-15，取代 0008 docstring 第 25-27 行的旧口径）：
不再用占位长者——那是往 elders 表塞假人，将来家属日报/健康采集/人设
遍历 elders 都要绕开它，是长期技术债；契约 Order.elder_id 本就是 Id|None，
数据库追平契约才顺。改为 elder_id 可空，同时强制留下 device_id / room_id
至少一个锚点，避免退化成完全无主、无人能追溯的工单。

只放宽 + 加列 + 建索引，不删列不改名（与 0003/0004/0008 同口径）：
- elder_id 放宽可空；存量行不动，不臆造设备/房间归属；
- device_id / room_id 可空，分别 FK 到 devices / rooms，新写入由服务端
  从会话注入（不采信客户端），身份已定的工单可只填 elder_id；
- 两个普通索引供护工看板按设备/房间检索。

downgrade 守卫：把 elder_id 恢复 NOT NULL 前，若库里存在无主工单
（elder_id IS NULL）PG 会硬失败并停在半路。守卫先带数量报错，要求
先清理或回填再回滚。离线 --sql 模式无活动连接，交给
scripts/check_downgrade_guards.py 只读取证（与 0004 同口径）。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0015_work_order_unassigned_help"
down_revision = "0014_call_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ★ alter_column 只改列属性；existing_type 必须给，PG 才能生成正确的 ALTER
    op.alter_column("work_orders", "elder_id", existing_type=sa.String(64), nullable=True)
    # ★ sa.ForeignKey("devices.device_id") 让新列引用设备表；列可空所以无主单也能落。
    #   约束名由 PG 自动推导为 work_orders_device_id_fkey，与 ORM 侧一致，alembic check 不漂移。
    op.add_column(
        "work_orders",
        sa.Column("device_id", sa.String(64), sa.ForeignKey("devices.device_id"), nullable=True),
    )
    op.add_column(
        "work_orders",
        sa.Column("room_id", sa.String(64), sa.ForeignKey("rooms.room_id"), nullable=True),
    )
    op.create_index("ix_work_orders_device_id", "work_orders", ["device_id"])
    op.create_index("ix_work_orders_room_id", "work_orders", ["room_id"])


def assert_no_unassigned(conn: sa.Connection) -> None:
    """★ 可单测的守卫纯逻辑：存在无主工单就带数量报错，绝不吞。

    抽成函数是为了不依赖真库也能验证——测试传假 conn 即可。
    """
    count = conn.execute(
        sa.text("SELECT count(*) FROM work_orders WHERE elder_id IS NULL")
    ).scalar_one()
    if count:
        raise RuntimeError(
            f"downgrade blocked: work_orders.elder_id has {count} NULL rows; "
            "clean or backfill before reverting 0015"
        )


def downgrade() -> None:
    # ★ as_sql 为真表示离线生成 SQL，没有活动连接可查，守卫交由外部脚本取证
    if not op.get_context().as_sql:
        assert_no_unassigned(op.get_bind())
    op.drop_index("ix_work_orders_room_id", table_name="work_orders")
    op.drop_index("ix_work_orders_device_id", table_name="work_orders")
    # ★ 删列即丢弃新增的设备/房间锚点，不做数据清理（都是 0015 写入的回填值）
    op.drop_column("work_orders", "room_id")
    op.drop_column("work_orders", "device_id")
    op.alter_column("work_orders", "elder_id", existing_type=sa.String(64), nullable=False)
