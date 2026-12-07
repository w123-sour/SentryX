"""数据模型：AGENTS.md 第七章 14 张核心表，SQLAlchemy 2.x + pgvector。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """所有 ORM 模型的基类，Alembic 的 target_metadata 指向它。"""


class Device(Base):
    """平板设备与房间绑定。"""

    __tablename__ = "devices"

    device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    room_id: Mapped[str] = mapped_column(String(64), ForeignKey("rooms.room_id"), index=True)
    device_jwt: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)


class Room(Base):
    """房间信息，双人间通过 occupant_ids 给出候选列表。"""

    __tablename__ = "rooms"

    room_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    bed_count: Mapped[int] = mapped_column(Integer, default=1)
    occupant_ids: Mapped[list[str]] = mapped_column(JSON, default=list)


class Elder(Base):
    """长者档案。"""

    __tablename__ = "elders"

    elder_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    birth_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    gender: Mapped[str | None] = mapped_column(String(10), nullable=True)
    persona_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("personas.persona_id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)


class Voiceprint(Base):
    """声纹注册库，embedding 为 CAM++ 192 维向量。"""

    __tablename__ = "voiceprints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), index=True)
    embedding: Mapped[Any] = mapped_column(Vector(192), nullable=False)
    sample_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Persona(Base):
    """人设模板：孙女 / 老同事 / 老兵等。"""

    __tablename__ = "personas"

    persona_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    personality: Mapped[str | None] = mapped_column(Text, nullable=True)
    greeting: Mapped[str | None] = mapped_column(Text, nullable=True)
    voice_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class MedicationPlan(Base):
    """用药计划，schedule 为确定性调度描述（JSON）。"""

    __tablename__ = "medication_plans"

    plan_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), index=True)
    drug_name: Mapped[str] = mapped_column(String(128), nullable=False)
    dose: Mapped[str] = mapped_column(String(64), nullable=False)
    schedule: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)


class HealthRecord(Base):
    """每日健康采集结构化落档。"""

    __tablename__ = "health_records"

    record_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), index=True)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    bp: Mapped[str | None] = mapped_column(String(32), nullable=True)
    sleep: Mapped[float | None] = mapped_column(Float, nullable=True)
    mood: Mapped[str | None] = mapped_column(String(32), nullable=True)
    chief_complaint: Mapped[str | None] = mapped_column(Text, nullable=True)


class ConversationThread(Base):
    """会话索引，thread_id 按 (elder_id, session_seq) 生成。"""

    __tablename__ = "conversation_threads"

    thread_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), index=True)
    device_id: Mapped[str] = mapped_column(String(64), ForeignKey("devices.device_id"))
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    identity_source: Mapped[str | None] = mapped_column(String(32), nullable=True)


class MemoryChunk(Base):
    """长期记忆向量，按 elder_id 硬隔离。"""

    __tablename__ = "memory_chunks"

    chunk_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), index=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[Any] = mapped_column(Vector(1024), nullable=True)
    category: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class WorkOrder(Base):
    """护工工单。"""

    __tablename__ = "work_orders"

    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), index=True)
    type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="open", index=True)
    assignee_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DecisionLog(Base):
    """System One 快决策日志，用于评测和误判分析。"""

    __tablename__ = "decision_logs"

    log_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("conversation_threads.thread_id"), index=True
    )
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), index=True)
    input_text: Mapped[str] = mapped_column(Text, nullable=False)
    intent: Mapped[str | None] = mapped_column(String(32), nullable=True)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_sensitive: Mapped[bool] = mapped_column(Boolean, default=False)
    escalated_to_s2: Mapped[bool] = mapped_column(Boolean, default=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_version: Mapped[str | None] = mapped_column(String(64), nullable=True)


class MediaItem(Base):
    """戏曲/电影素材库（教学模拟数据）。type: opera / movie。"""

    __tablename__ = "media_library"

    media_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    type: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    genre: Mapped[str | None] = mapped_column(String(64), nullable=True)
    era: Mapped[str | None] = mapped_column(String(32), nullable=True)
    artist: Mapped[str | None] = mapped_column(String(128), nullable=True)
    media_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    duration: Mapped[int | None] = mapped_column(Integer, nullable=True)
    copyright_status: Mapped[str] = mapped_column(String(32), default="licensed")


class MediaHistory(Base):
    """点播记录与偏好学习。"""

    __tablename__ = "media_history"

    history_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), index=True)
    media_id: Mapped[str] = mapped_column(String(64), ForeignKey("media_library.media_id"))
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completion_rate: Mapped[float | None] = mapped_column(Float, nullable=True)


class StaffToken(Base):
    """护工临时访问 token（刷工牌换取）。"""

    __tablename__ = "staff_tokens"

    token: Mapped[str] = mapped_column(String(512), primary_key=True)
    staff_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    device_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("devices.device_id"), nullable=True
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# 向量索引：pgvector HNSW + cosine 距离，声纹与长期记忆检索都走它
Index(
    "ix_voiceprints_embedding",
    Voiceprint.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
)
Index(
    "ix_memory_chunks_embedding",
    MemoryChunk.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
)
