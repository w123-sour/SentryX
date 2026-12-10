"""care idempotency: 幂等回执两条唯一口径改为部分唯一索引

Revision ID: 0009_care_idem_partial_unique
Revises: 0008_care_persistence
Create Date: 2026-12-10

成员三复核 0008 真库后续修订：0008 的两条唯一约束作用于全表，导致
申请类（target_id IS NULL）与目标类（target_id 非空）回执互相挤占同一
去重空间——同一 actor 用同一个 key 先申请再认领/审批时，第二条写入会
被 actor_key 约束误判为重复。本修订 drop 两条全表约束，改为两条按
target_id 空否切分的部分唯一索引：

- uq_care_idem_actor_key  (operation, actor_id, idempotency_key)           WHERE target_id IS NULL
- uq_care_idem_target_key (operation, target_id, actor_id, idempotency_key) WHERE target_id IS NOT NULL

target_id 语义（成员三对齐）：审批回执 target_id = change_id，认领回执
target_id = order_id，两者都落在 target 口径那条索引上（target_id IS NOT NULL）；
申请回执 target_id 留 NULL，走 actor 口径。审批按 change_id 去重口径不变。
索引名沿用 0008，便于监控与真库断言；只改约束形态，不改列、不改语义。

0008 侧同时把 ck_work_orders_kind 改为 NOT VALID（兑现其 docstring 对
"未知旧值仍可读"的承诺），本迁移不动该约束。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_care_idem_partial_unique"
down_revision = "0008_care_persistence"
branch_labels = None
depends_on = None

_TABLE = "care_idempotency_receipts"


def upgrade() -> None:
    # 全表唯一约束 → 部分唯一索引：两类回执各走各的去重空间，互不挤占
    op.drop_constraint("uq_care_idem_actor_key", _TABLE, type_="unique")
    op.drop_constraint("uq_care_idem_target_key", _TABLE, type_="unique")
    op.create_index(
        "uq_care_idem_actor_key",
        _TABLE,
        ["operation", "actor_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("target_id IS NULL"),
    )
    op.create_index(
        "uq_care_idem_target_key",
        _TABLE,
        ["operation", "target_id", "actor_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("target_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_care_idem_actor_key", table_name=_TABLE)
    op.drop_index("uq_care_idem_target_key", table_name=_TABLE)
    op.create_unique_constraint(
        "uq_care_idem_actor_key",
        _TABLE,
        ["operation", "actor_id", "idempotency_key"],
    )
    op.create_unique_constraint(
        "uq_care_idem_target_key",
        _TABLE,
        ["operation", "target_id", "actor_id", "idempotency_key"],
    )
