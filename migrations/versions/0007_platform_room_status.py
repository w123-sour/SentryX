"""platform room status: 补 rooms.status 列，对齐契约 Room DTO

Revision ID: 0007_platform_room_status
Revises: 0006_services_ledger_tables
Create Date: 2026-12-08

0003 漏加 rooms.status（契约 RoomCreate / RoomPatch / Room 均带 status），
0003 已应用不可回改，只能向前补列：NOT NULL + server_default 'active'，
存量房间一律视为在用。内存 / 真库双仓储据此同合同实现"停用房间拒绝绑定"。

编号说明：成员 1 独占迁移合并权；本 revision 基于当时 origin/dev（0006）追加，
单 head。文档原预留给成员 3 的 0007 编号顺延，已在团队同步。
downgrade 删列；回退前须确认无 inactive 房间（与 0004 同口径记入 Day09 风险）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0007_platform_room_status"
down_revision = "0006_services_ledger_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "rooms",
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
    )


def downgrade() -> None:
    op.drop_column("rooms", "status")
