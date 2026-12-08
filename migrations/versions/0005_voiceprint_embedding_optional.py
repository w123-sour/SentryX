"""voiceprint embedding optional: 声纹真实向量不落业务库

Revision ID: 0005_voiceprint_embedding_optional
Revises: 0004_platform_legacy_relax
Create Date: 2026-12-08

0001 把 voiceprints.embedding 设成 Vector(192) NOT NULL，等于强制真实声纹向量写进
业务库；而 PRD §13 要求真实提取的测试向量默认只在本地验收环境临时使用，持久化须先
确认课程授权、加密与清理方式，且语音服务不得持业务库凭据（成员 4 v3.3 §5.3）。

本迁移只把该列放宽为可空，不删列、不改索引：
- 生产写入：voiceprints 只存元数据（elder_id / sample_url / created_at / expires_at），
  embedding 留空，真实向量由语音服务存在自己本地并按 72 小时清理；
- CI 取证：需要固定向量跑误识率时，仍可显式写入合成向量，不影响 index。

upgrade 无数据风险；downgrade 恢复 NOT NULL 前必须确认该列无 NULL 行，
否则 PG 会拒绝（与 0004 同口径，不做静默回填）。
"""

from __future__ import annotations

from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0005_voiceprint_embedding_optional"
down_revision = "0004_platform_legacy_relax"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ★ 只放宽可空性：索引 ix_voiceprints_embedding 与类型 Vector(192) 保持不变
    op.alter_column(
        "voiceprints",
        "embedding",
        existing_type=Vector(192),
        existing_nullable=False,
        nullable=True,
    )


def downgrade() -> None:
    # ★ 恢复 NOT NULL 的前提：该列无 NULL 行（有真实向量或 CI 合成向量），否则 PG 拒绝
    op.alter_column(
        "voiceprints",
        "embedding",
        existing_type=Vector(192),
        existing_nullable=True,
        nullable=False,
    )
