"""add room_no to rooms

Revision ID: 0002_add_room_no
Revises: 0001_initial
Create Date: 2026-12-07
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。
# ★ 本文件已从 __pycache__ 的 pyc 残骸还原：库上 alembic_version 就是这一版，
# ★ upgrade/downgrade 与库上现状逐字对应，不要改动内容，否则版本链对不上。

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002_add_room_no"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("rooms", sa.Column("room_no", sa.String(32), nullable=True))
    op.create_index("ix_rooms_room_no", "rooms", ["room_no"])


def downgrade() -> None:
    op.drop_index("ix_rooms_room_no", table_name="rooms")
    op.drop_column("rooms", "room_no")
