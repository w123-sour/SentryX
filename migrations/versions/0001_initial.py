"""initial schema: AGENTS.md 第七章 14 张表 + pgvector HNSW 索引

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-07
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "rooms",
        sa.Column("room_id", sa.String(64), primary_key=True),
        sa.Column("bed_count", sa.Integer, nullable=False, server_default="1"),
        sa.Column("occupant_ids", sa.JSON, nullable=False),
    )

    op.create_table(
        "personas",
        sa.Column("persona_id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("avatar_url", sa.String(512)),
        sa.Column("personality", sa.Text),
        sa.Column("greeting", sa.Text),
        sa.Column("voice_id", sa.String(64)),
    )

    op.create_table(
        "elders",
        sa.Column("elder_id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("birth_date", sa.Date),
        sa.Column("gender", sa.String(10)),
        sa.Column("persona_id", sa.String(64), sa.ForeignKey("personas.persona_id")),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
    )
    op.create_index("ix_elders_status", "elders", ["status"])

    op.create_table(
        "devices",
        sa.Column("device_id", sa.String(64), primary_key=True),
        sa.Column("room_id", sa.String(64), sa.ForeignKey("rooms.room_id"), nullable=False),
        sa.Column("device_jwt", sa.String(512), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default="active"),
    )
    op.create_index("ix_devices_room_id", "devices", ["room_id"])
    op.create_index("ix_devices_status", "devices", ["status"])

    op.create_table(
        "voiceprints",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("elder_id", sa.String(64), sa.ForeignKey("elders.elder_id"), nullable=False),
        sa.Column("embedding", Vector(192), nullable=False),
        sa.Column("sample_url", sa.String(512)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_voiceprints_elder_id", "voiceprints", ["elder_id"])
    op.create_index(
        "ix_voiceprints_embedding",
        "voiceprints",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    op.create_table(
        "medication_plans",
        sa.Column("plan_id", sa.String(64), primary_key=True),
        sa.Column("elder_id", sa.String(64), sa.ForeignKey("elders.elder_id"), nullable=False),
        sa.Column("drug_name", sa.String(128), nullable=False),
        sa.Column("dose", sa.String(64), nullable=False),
        sa.Column("schedule", sa.JSON, nullable=False),
        sa.Column("start_date", sa.Date),
        sa.Column("end_date", sa.Date),
    )
    op.create_index("ix_medication_plans_elder_id", "medication_plans", ["elder_id"])

    op.create_table(
        "health_records",
        sa.Column("record_id", sa.String(64), primary_key=True),
        sa.Column("elder_id", sa.String(64), sa.ForeignKey("elders.elder_id"), nullable=False),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("bp", sa.String(32)),
        sa.Column("sleep", sa.Float),
        sa.Column("mood", sa.String(32)),
        sa.Column("chief_complaint", sa.Text),
    )
    op.create_index("ix_health_records_elder_id", "health_records", ["elder_id"])

    op.create_table(
        "conversation_threads",
        sa.Column("thread_id", sa.String(128), primary_key=True),
        sa.Column("elder_id", sa.String(64), sa.ForeignKey("elders.elder_id"), nullable=False),
        sa.Column("device_id", sa.String(64), sa.ForeignKey("devices.device_id"), nullable=False),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("identity_source", sa.String(32)),
    )
    op.create_index("ix_conversation_threads_elder_id", "conversation_threads", ["elder_id"])

    op.create_table(
        "memory_chunks",
        sa.Column("chunk_id", sa.String(64), primary_key=True),
        sa.Column("elder_id", sa.String(64), sa.ForeignKey("elders.elder_id"), nullable=False),
        sa.Column("content", sa.Text, nullable=False),
        sa.Column("embedding", Vector(1024)),
        sa.Column("category", sa.String(32)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_memory_chunks_elder_id", "memory_chunks", ["elder_id"])
    op.create_index("ix_memory_chunks_category", "memory_chunks", ["category"])
    op.create_index(
        "ix_memory_chunks_embedding",
        "memory_chunks",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    op.create_table(
        "work_orders",
        sa.Column("order_id", sa.String(64), primary_key=True),
        sa.Column("elder_id", sa.String(64), sa.ForeignKey("elders.elder_id"), nullable=False),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="open"),
        sa.Column("assignee_id", sa.String(64)),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_work_orders_elder_id", "work_orders", ["elder_id"])
    op.create_index("ix_work_orders_type", "work_orders", ["type"])
    op.create_index("ix_work_orders_status", "work_orders", ["status"])

    op.create_table(
        "decision_logs",
        sa.Column("log_id", sa.String(64), primary_key=True),
        sa.Column(
            "thread_id",
            sa.String(128),
            sa.ForeignKey("conversation_threads.thread_id"),
            nullable=False,
        ),
        sa.Column("elder_id", sa.String(64), sa.ForeignKey("elders.elder_id"), nullable=False),
        sa.Column("input_text", sa.Text, nullable=False),
        sa.Column("intent", sa.String(32)),
        sa.Column("confidence", sa.Float),
        sa.Column("is_sensitive", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("escalated_to_s2", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("latency_ms", sa.Integer),
        sa.Column("model_version", sa.String(64)),
    )
    op.create_index("ix_decision_logs_thread_id", "decision_logs", ["thread_id"])
    op.create_index("ix_decision_logs_elder_id", "decision_logs", ["elder_id"])

    op.create_table(
        "media_library",
        sa.Column("media_id", sa.String(64), primary_key=True),
        sa.Column("type", sa.String(16), nullable=False),
        sa.Column("title", sa.String(256), nullable=False),
        sa.Column("genre", sa.String(64)),
        sa.Column("era", sa.String(32)),
        sa.Column("artist", sa.String(128)),
        sa.Column("media_url", sa.String(512)),
        sa.Column("duration", sa.Integer),
        sa.Column("copyright_status", sa.String(32), nullable=False, server_default="licensed"),
    )
    op.create_index("ix_media_library_type", "media_library", ["type"])

    op.create_table(
        "media_history",
        sa.Column("history_id", sa.String(64), primary_key=True),
        sa.Column("elder_id", sa.String(64), sa.ForeignKey("elders.elder_id"), nullable=False),
        sa.Column(
            "media_id", sa.String(64), sa.ForeignKey("media_library.media_id"), nullable=False
        ),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("completion_rate", sa.Float),
    )
    op.create_index("ix_media_history_elder_id", "media_history", ["elder_id"])

    op.create_table(
        "staff_tokens",
        sa.Column("token", sa.String(512), primary_key=True),
        sa.Column("staff_id", sa.String(64), nullable=False),
        sa.Column("device_id", sa.String(64), sa.ForeignKey("devices.device_id")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_staff_tokens_staff_id", "staff_tokens", ["staff_id"])


def downgrade() -> None:
    for table in (
        "staff_tokens",
        "media_history",
        "media_library",
        "decision_logs",
        "work_orders",
        "memory_chunks",
        "conversation_threads",
        "health_records",
        "medication_plans",
        "voiceprints",
        "devices",
        "elders",
        "personas",
        "rooms",
    ):
        op.drop_table(table)
    op.execute("DROP EXTENSION IF EXISTS vector")
