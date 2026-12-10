"""voiceprint consent: 有效声纹唯一 + 同意审计表

Revision ID: 0010_voiceprint_consent
Revises: 0009_care_idem_partial_unique
Create Date: 2026-12-10

成员四 U4 收尾项（成员 1 域）：

1. `voiceprints` 加 `revoked_at`。撤销用软删除，历史行保留可审计；不能拿
   `expires_at` 代替——那是语音服务 72 小时清理期限，语义不同，且部分唯一索引的
   WHERE 谓词必须是不可变表达式，不能写 `now()`。
2. 同一位长者同时只允许一条有效声纹：部分唯一索引
   `uq_voiceprints_elder_active ON voiceprints(elder_id) WHERE revoked_at IS NULL`。
   升级前先回填——同一 `elder_id` 有多条时只保留最新一条（`created_at` 最大，
   同刻再按 `id` 最大）为有效，其余置 `revoked_at = now()`，否则建索引会失败。
   当前库里通常没有重复行，回填仍必须写：别人的库可能有。
3. 新表 `voiceprint_consents` 记「谁、以什么身份、凭什么注册/撤销」。只存事实
   （`action` / `method` / `actor_*`），不存录音、不存向量。撤销是软删除，
   审计行不删不改。

004 的 `ck_` 约束风格沿用：枚举值用 `CheckConstraint` 钉死，越权角色写不进去。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0010_voiceprint_consent"
down_revision = "0009_care_idem_partial_unique"
branch_labels = None
depends_on = None

_VOICEPRINTS = "voiceprints"
_CONSENTS = "voiceprint_consents"

# 回填：每个 elder_id 只留最新一条有效行，其余置为已撤销。
# 用窗口函数而不是相关子查询，避免同一 elder 多条时 O(n²)。
_BACKFILL = sa.text(
    """
    UPDATE voiceprints AS v
    SET revoked_at = now()
    FROM (
        SELECT id,
               row_number() OVER (
                   PARTITION BY elder_id ORDER BY created_at DESC, id DESC
               ) AS rn
        FROM voiceprints
        WHERE revoked_at IS NULL
    ) AS ranked
    WHERE v.id = ranked.id AND ranked.rn > 1
    """
)


def upgrade() -> None:
    op.add_column(
        _VOICEPRINTS,
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(_BACKFILL)
    op.create_index(
        "uq_voiceprints_elder_active",
        _VOICEPRINTS,
        ["elder_id"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )

    op.create_table(
        _CONSENTS,
        sa.Column("consent_id", sa.String(64), primary_key=True),
        sa.Column(
            "elder_id",
            sa.String(64),
            sa.ForeignKey("elders.elder_id", name="fk_voiceprint_consents_elder_id"),
            nullable=False,
        ),
        sa.Column("actor_id", sa.String(64), nullable=False),
        sa.Column("actor_role", sa.String(16), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("method", sa.String(16), nullable=False),
        sa.Column("note", sa.String(200), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "action IN ('enroll', 'revoke', 'renew')", name="ck_voiceprint_consents_action"
        ),
        sa.CheckConstraint(
            "actor_role IN ('device', 'staff')",
            name="ck_voiceprint_consents_actor_role",
        ),
        sa.CheckConstraint(
            "method IN ('voice', 'staff_token')", name="ck_voiceprint_consents_method"
        ),
    )
    op.create_index("ix_voiceprint_consents_elder_id", _CONSENTS, ["elder_id"])
    op.create_index("ix_voiceprint_consents_elder_created", _CONSENTS, ["elder_id", "created_at"])


def downgrade() -> None:
    # ★ 回退后 `revoked_at` 整列丢失：撤销过的历史行会被重新视为"有效"，同一长者
    #   可能重新出现多条有效声纹。回退前先人工清理（删掉不该再算有效的行），
    #   回退后也要跑一遍核查；这不是无损操作，不能当普通降级看。
    op.drop_index("ix_voiceprint_consents_elder_created", table_name=_CONSENTS)
    op.drop_index("ix_voiceprint_consents_elder_id", table_name=_CONSENTS)
    op.drop_table(_CONSENTS)
    op.drop_index("uq_voiceprints_elder_active", table_name=_VOICEPRINTS)
    op.drop_column(_VOICEPRINTS, "revoked_at")
