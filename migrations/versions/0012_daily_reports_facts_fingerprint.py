"""daily_reports 加 facts_fingerprint 列

Revision ID: 0012_daily_reports_facts_fingerprint
Revises: 0011_platform_idem
Create Date: 2026-12-11

services 域 ReportService.synthesize 从 CareGateway.daily_facts 取事实，
合成 summary + audio_url 时算了事实列表的 SHA-256 指纹——但这个指纹之前
没进库，导致：
1. facts 变了但 summary 没变时，服务端无法判定"要不要 bump report_version"
2. 家属日报重放幂等性靠 summary 文本匹配，事实层漂移会静默漏 bump

本 revision 在 daily_reports 加 `facts_fingerprint CHAR(64)`：
- nullable=True：老记录没有指纹，回填时再扫一遍，过渡期允许 NULL
- 与 services/report.py::_synthesize 口径同源（SHA-256 hex digest）
- 将来可以叠加 CHECK：facts_fingerprint IS NOT NULL WHEN status='ready'
  但先不硬上，等 SqlDailyReportRepo 写路径落稳再补约束
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012_daily_reports_facts_fingerprint"
down_revision = "0011_platform_idem"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "daily_reports",
        sa.Column(
            "facts_fingerprint",
            sa.String(64),
            nullable=True,
            comment="SHA-256 hex digest of daily_facts list (services domain)",
        ),
    )


def downgrade() -> None:
    op.drop_column("daily_reports", "facts_fingerprint")
