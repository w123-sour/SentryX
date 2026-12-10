"""platform 域幂等回执表

Revision ID: 0011_platform_idem
Revises: 0010_voiceprint_consent
Create Date: 2026-12-10

`POST /platform/voiceprints` 走 `expose(..., idempotent=True)`：同一个
`Idempotency-Key` 重试必须回放同一结果，否则重试会多一条 enroll + 一次撤销，
审计里全是噪音，而且 409 本来是并发语义、会被重试污染。

不复用 `care_idempotency_receipts`：那张表的 `operation / target_id` 语义与工单
申请/认领审批的去重口径绑定，0009 刚把它拆成两条部分唯一索引，跨域复用会把
谓词再次搞复杂。本表只做 platform 域 key → 响应快照。

去重口径：`(operation, actor_id, idempotency_key)` 唯一；同一 key 换了 body 由
应用层按 `request_hash` 比对回 409 `IDEMPOTENCY_CONFLICT`，库层只保证"一个 key 一行"。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0011_platform_idem"
down_revision = "0010_voiceprint_consent"
branch_labels = None
depends_on = None

_TABLE = "platform_idempotency_receipts"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("response", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "operation", "actor_id", "idempotency_key", name="uq_platform_idem_key"
        ),
    )
    # 回执按 actor + 时间检索（排障用），不额外给 operation 建索引：三列唯一键已够
    op.create_index("ix_platform_idem_actor_created", _TABLE, ["actor_id", "created_at"])
    # 撤销后物理擦除 8766 向量的待办标记：擦除失败时留账，别只写 warn 日志就丢掉
    op.add_column(
        "voiceprints",
        sa.Column(
            "vector_delete_pending",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("voiceprints", "vector_delete_pending")
    op.drop_index("ix_platform_idem_actor_created", table_name=_TABLE)
    op.drop_table(_TABLE)
