"""数据模型：AGENTS.md 第七章 14 张核心表，SQLAlchemy 2.x + pgvector。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """所有 ORM 模型的基类，Alembic 的 target_metadata 指向它。"""


class Device(Base):
    """平板设备与房间绑定。"""

    __tablename__ = "devices"

    device_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    room_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("rooms.room_id"), nullable=True, index=True
    )
    device_jwt: Mapped[str | None] = mapped_column(String(512), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    # ★ 0003 新增 label + 乐观锁版本；0004 放宽旧字段可空（契约允许未绑定设备、凭证走登记表）
    label: Mapped[str | None] = mapped_column(String(128), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1", default=1)


class Room(Base):
    """房间信息，双人间通过 occupant_ids 给出候选列表。"""

    __tablename__ = "rooms"

    room_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    bed_count: Mapped[int] = mapped_column(Integer, default=1)
    occupant_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    # ★ room_no 是 0002 已加列，之前 ORM 漏了；本次补齐，否则 alembic check 报漂移
    room_no: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    building_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    room_label: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # ★ 0007 补列：契约 Room DTO 带 status 而 0003 漏加；存量行默认 active
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="active", default="active"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1", default=1)


class Elder(Base):
    """长者档案。"""

    __tablename__ = "elders"

    elder_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    birth_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    gender: Mapped[str | None] = mapped_column(String(10), nullable=True)
    persona_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("personas.persona_id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    # ★ 0003 新增 display_name 对齐 DTO；0004 放宽旧 name 可空，仓储只写新列
    display_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1", default=1)


class Voiceprint(Base):
    """声纹注册库，只存元数据。

    `embedding` 为 CAM++ 192 维向量，自 `0005` 起可空：真实向量由语音服务自己保管
    （#79 起长期落盘，不再按 72 小时清理），业务库不落真实向量；该列只供 CI 固定向量取证。

    `revoked_at` 自 `0010` 起：同一长者同时只允许一条有效声纹（`revoked_at IS NULL`），
    由部分唯一索引 `uq_voiceprints_elder_active` 兜底。重注册时旧行置 `revoked_at`，
    模型侧用 `expires_at` 表达语音服务的 72 小时清理期限，两列语义不同，别混用。
    """

    __tablename__ = "voiceprints"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), index=True)
    embedding: Mapped[Any | None] = mapped_column(Vector(192), nullable=True)
    sample_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 0011：撤销后待物理擦除的标记。撤销是库内事实、擦除是 8766 的副作用，
    # 擦除失败不能只留一行 warn 日志；`true` 行由运维/巡检脚本补删后清位。
    vector_delete_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=false()
    )


class VoiceprintConsent(Base):
    """声纹同意审计：注册/撤销的「谁、以什么身份、凭什么」只记事实，不记音频。

    只存结论与来源方式（`method`），不存录音、不存原始向量、不存 `elder_id` 之外的
    生物特征派生值；撤销走软删除，审计行不删不改。
    """

    __tablename__ = "voiceprint_consents"

    consent_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), index=True)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "action IN ('enroll', 'revoke', 'renew')", name="ck_voiceprint_consents_action"
        ),
        CheckConstraint(
            "actor_role IN ('device', 'staff', 'operator')",
            name="ck_voiceprint_consents_actor_role",
        ),
        CheckConstraint("method IN ('voice', 'staff_token')", name="ck_voiceprint_consents_method"),
        Index("ix_voiceprint_consents_elder_created", "elder_id", "created_at"),
    )


class Persona(Base):
    """人设模板：孙女 / 老同事 / 老兵等。"""

    __tablename__ = "personas"

    persona_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    avatar_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    personality: Mapped[str | None] = mapped_column(Text, nullable=True)
    greeting: Mapped[str | None] = mapped_column(Text, nullable=True)
    voice_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # ★ 0003 新增：平台 DTO 的 display_name/vrm_ref/voice_ref/status/version
    display_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    vrm_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    voice_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="active", default="active"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1", default=1)


class MedicationPlan(Base):
    """用药计划。旧列为历史兼容，Care 契约字段由 0008 补齐，同名共存不删列。"""

    __tablename__ = "medication_plans"

    plan_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), index=True)
    drug_name: Mapped[str] = mapped_column(String(128), nullable=False)
    dose: Mapped[str] = mapped_column(String(64), nullable=False)
    schedule: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    # 0008：medication_label 由 drug_name 回填，存量 version 一律 1
    medication_label: Mapped[str] = mapped_column(String(128), nullable=False)
    schedule_times: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    starts_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    ends_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="active", default="active"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1", default=1)

    __table_args__ = (
        CheckConstraint("status IN ('active','inactive')", name="ck_medication_plans_status"),
        CheckConstraint("version >= 1", name="ck_medication_plans_version"),
    )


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

    # ★ 0013 补 Care 契约列；写入侧同时维护上面三个旧列（bp='{systolic}/{diastolic}'、
    #   sleep=sleep_hours），否则读旧列的报表/看板会看不到新数据
    thread_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    systolic: Mapped[int | None] = mapped_column(Integer, nullable=True)
    diastolic: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sleep_hours: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="self_report", default="self_report"
    )
    grade: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="undetermined", default="undetermined"
    )
    review_state: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="none", default="none"
    )
    missing_fields: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb"), default=list
    )
    matched_rules: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb"), default=list
    )
    # ★ 0016 E10-D：来源事件号（turn_id / call_id / reminder_id），手动采集留 NULL
    source_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        CheckConstraint("systolic > 0", name="ck_health_records_systolic"),
        CheckConstraint("diastolic > 0", name="ck_health_records_diastolic"),
        CheckConstraint("sleep_hours BETWEEN 0 AND 24", name="ck_health_records_sleep_hours"),
        CheckConstraint("source IN ('self_report')", name="ck_health_records_source"),
        CheckConstraint(
            "grade IN ('green','yellow','red','undetermined')", name="ck_health_records_grade"
        ),
        CheckConstraint(
            "review_state IN ('none','pending_staff','pending_doctor','resolved')",
            name="ck_health_records_review_state",
        ),
        # ★ 时间线倒序读；DESC 与迁移同口径，否则 alembic check 会误判为"待重建"
        Index("ix_health_records_elder_recorded", "elder_id", text("recorded_at DESC")),
        # ★ 一个会话至多一条待处理事项，review_health 按 thread_id 定位不会歧义
        Index(
            "uq_health_records_pending_thread",
            "thread_id",
            unique=True,
            postgresql_where=text(
                "thread_id IS NOT NULL AND review_state IN ('pending_staff','pending_doctor')"
            ),
        ),
        # ★ 0016：非空来源事件号唯一，防同一事件重复落档；与迁移同口径
        Index(
            "uq_health_records_source_event",
            "source_event_id",
            unique=True,
            postgresql_where=text("source_event_id IS NOT NULL"),
        ),
    )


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
    """护工工单。type 列承载 Care 契约的 kind（0008 翻译旧值），不新建 kind 列。"""

    __tablename__ = "work_orders"

    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # ★ 0015：身份未定求助允许无长者；device_id/room_id 留锚点，至少其一非空由写入侧保证
    elder_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("elders.elder_id"), nullable=True, index=True
    )
    device_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("devices.device_id"), nullable=True, index=True
    )
    room_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("rooms.room_id"), nullable=True, index=True
    )
    type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="open", index=True)
    assignee_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # 0008：来源/楼栋可空，历史行不臆造；version 存量 1
    source_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    building_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1", default=1)

    __table_args__ = (
        CheckConstraint(
            "type IN ('missed_dose','sensitive_event','health_alert','help_request',"
            "'identity_verify')",
            name="ck_work_orders_kind",
        ),
        CheckConstraint("version >= 1", name="ck_work_orders_version"),
        # ★ 0008 建的两个索引：模型要与数据库同口径，否则 alembic check 会误判为"待删除"
        Index(
            "uq_work_orders_source",
            "source_event_id",
            unique=True,
            postgresql_where=text("source_event_id IS NOT NULL"),
        ),
        Index("ix_work_orders_building_status", "building_id", "status"),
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


# ---- 平台域新增表（0003_platform_contract），与 platform/api.py 的 DTO 一一对齐 ----


class DeviceBinding(Base):
    """设备当前绑定；binding_version 递增后旧会话必须失效。"""

    __tablename__ = "device_bindings"

    device_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("devices.device_id"), primary_key=True
    )
    room_id: Mapped[str] = mapped_column(String(64), ForeignKey("rooms.room_id"), nullable=False)
    bed_no: Mapped[int] = mapped_column(Integer, nullable=False)
    elder_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("elders.elder_id"), nullable=True, index=True
    )
    binding_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="1", default=1
    )
    # ★ 同一房间同一床位只能被一台设备占用，并发下由数据库兜底
    __table_args__ = (UniqueConstraint("room_id", "bed_no", name="uq_device_bindings_room_bed"),)


class AccessBinding(Base):
    """授权关系：护工按楼栋，医生/家属按长者，不能混填。"""

    __tablename__ = "access_bindings"

    binding_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    building_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    elder_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="active", default="active"
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1", default=1)
    __table_args__ = (
        CheckConstraint("role IN ('staff', 'doctor', 'family')", name="ck_access_bindings_role"),
        CheckConstraint(
            "(role = 'staff' AND building_id IS NOT NULL AND elder_id IS NULL) OR "
            "(role IN ('doctor', 'family') AND elder_id IS NOT NULL AND building_id IS NULL)",
            name="ck_access_bindings_scope",
        ),
        Index(
            "uq_access_bindings_active",
            "actor_id",
            "role",
            "building_id",
            "elder_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )


class PlatformAccount(Base):
    """人员账号：5 角色，密码只作教学种子。"""

    __tablename__ = "platform_accounts"

    actor_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    password: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    __table_args__ = (
        CheckConstraint(
            "role IN ('device', 'staff', 'doctor', 'family', 'operator')",
            name="ck_platform_accounts_role",
        ),
    )


class DeviceRegistration(Base):
    """设备登记凭证：device_id + registration_token 换取会话。"""

    __tablename__ = "device_registrations"

    device_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("devices.device_id"), primary_key=True
    )
    registration_token: Mapped[str] = mapped_column(String(256), nullable=False)


class PlatformSession(Base):
    """平台会话：binding_version 与设备绑定版本比对，换绑即失效。"""

    __tablename__ = "platform_sessions"

    token: Mapped[str] = mapped_column(String(256), primary_key=True)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    room_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    elder_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    binding_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    identity_mode: Mapped[str] = mapped_column(String(20), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )


class Preference(Base):
    """低敏偏好：更正时旧项置 superseded 并回填 superseded_by，新项 active。

    写入顺序只能是"先改旧 → 插新"：partial unique 索引没有延迟语义，
    `superseded_by` 用延迟外键放行前向引用（见 0006 迁移）。
    """

    __tablename__ = "preferences"

    preference_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    elder_id: Mapped[str] = mapped_column(String(64), nullable=False)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="active", default="active"
    )
    source_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    superseded_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["elder_id"], ["elders.elder_id"], name="fk_preferences_elder_id", ondelete="RESTRICT"
        ),
        # ★ 自引用用 NO ACTION：RESTRICT 不可延迟，与 INITIALLY DEFERRED 组合会误判"删除也能延迟"
        ForeignKeyConstraint(
            ["superseded_by"],
            ["preferences.preference_id"],
            name="fk_preferences_superseded_by",
            deferrable=True,
            initially="DEFERRED",
            ondelete="NO ACTION",
        ),
        CheckConstraint("status IN ('active', 'superseded')", name="ck_preferences_status"),
        CheckConstraint(
            "status <> 'superseded' OR superseded_by IS NOT NULL",
            name="ck_preferences_superseded_link",
        ),
        Index("ix_preferences_elder_id", "elder_id"),
        # ★ 同一长者同一 key 只能有一条 active；部分索引，不带延迟语义
        Index(
            "uq_preferences_active",
            "elder_id",
            "key",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )


class DailyReport(Base):
    """家属日报内容表：按 (elder_id, business_date) 唯一，版本在行内递增。"""

    __tablename__ = "daily_reports"

    report_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    elder_id: Mapped[str] = mapped_column(String(64), nullable=False)
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    audio_url: Mapped[str | None] = mapped_column(String(512), nullable=True)
    report_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # services 域 ReportService.synthesize 计算的 daily_facts 列表 SHA-256 指纹。
    # facts 变了但 summary 没变时，服务端据此判定"要不要 bump report_version"。
    # ★ comment 与 0012 迁移里写的列注释必须逐字一致，否则 alembic check 报 modify_comment
    facts_fingerprint: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="SHA-256 hex digest of daily_facts list (services domain)",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["elder_id"],
            ["elders.elder_id"],
            name="fk_daily_reports_elder_id",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("elder_id", "business_date", name="uq_daily_reports_elder_date"),
        CheckConstraint("status IN ('ready', 'empty')", name="ck_daily_reports_status"),
        # ★ 与 services/api.py::DailyReport.check_status 同一条规则：空态不许带内容或版本
        CheckConstraint(
            "(status = 'empty' AND summary IS NULL AND audio_url IS NULL "
            "AND report_version IS NULL) OR (status = 'ready' AND summary IS NOT NULL "
            "AND report_version >= 1)",
            name="ck_daily_reports_content",
        ),
    )


class SimulatedNotification(Base):
    """模拟推送事实表：每行是"某版本日报 → 某渠道"的一次推送。"""

    __tablename__ = "simulated_notifications"

    notification_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    elder_id: Mapped[str] = mapped_column(String(64), nullable=False)
    business_date: Mapped[date] = mapped_column(Date, nullable=False)
    report_version: Mapped[int] = mapped_column(Integer, nullable=False)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="queued", default="queued"
    )
    error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    receipt_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["elder_id"],
            ["elders.elder_id"],
            name="fk_simulated_notifications_elder_id",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "elder_id",
            "business_date",
            "report_version",
            "channel",
            name="uq_simulated_notifications_target",
        ),
        CheckConstraint("report_version >= 1", name="ck_simulated_notifications_version"),
        CheckConstraint(
            "channel IN ('official_account', 'sms', 'app')",
            name="ck_simulated_notifications_channel",
        ),
        CheckConstraint(
            "status IN ('queued', 'simulated_sent', 'failed')",
            name="ck_simulated_notifications_status",
        ),
        CheckConstraint(
            "error_code IS NULL OR error_code IN ('channel_unavailable', "
            "'recipient_unreachable', 'rate_limited', 'template_mismatch', 'unknown')",
            name="ck_simulated_notifications_error_code",
        ),
        # ★ 三态与回执、错误码成对锁死：无真实回执不得 simulated_sent
        CheckConstraint(
            "(status = 'queued' AND receipt_ref IS NULL AND sent_at IS NULL "
            "AND error_code IS NULL) OR (status = 'simulated_sent' AND receipt_ref IS NOT NULL "
            "AND sent_at IS NOT NULL AND error_code IS NULL) OR (status = 'failed' "
            "AND error_code IS NOT NULL AND sent_at IS NULL AND receipt_ref IS NULL)",
            name="ck_simulated_notifications_receipt",
        ),
    )


class ReminderInstance(Base):
    """E07 提醒实例；唯一 (plan_id, scheduled_at)，快照冻结计划原版本。"""

    __tablename__ = "reminder_instances"

    reminder_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    plan_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("medication_plans.plan_id"), nullable=False
    )
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), nullable=False)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    plan_version: Mapped[int] = mapped_column(Integer, nullable=False)
    plan_snapshot: Mapped[Any] = mapped_column(JSONB, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    last_outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        UniqueConstraint("plan_id", "scheduled_at", name="uq_reminder_plan_schedule"),
        CheckConstraint(
            "state IN ('waiting','confirmed','escalated')", name="ck_reminder_instance_state"
        ),
        CheckConstraint(
            "last_outcome IS NULL OR last_outcome IN ('confirmed','not_taken','refused','unclear')",
            name="ck_reminder_instance_outcome",
        ),
        CheckConstraint("plan_version >= 1", name="ck_reminder_instance_version"),
        # ★ 0008 建的普通索引：待执行提醒按状态+到期时间拉取，模型补齐避免漂移误判
        Index("ix_reminder_instances_waiting_due", "state", "scheduled_at"),
    )


class ReminderCallAttempt(Base):
    """E07 呼叫尝试；投递结果与 Outbox 发布确认分开保存。"""

    __tablename__ = "reminder_call_attempts"

    reminder_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("reminder_instances.reminder_id"), nullable=False, primary_key=True
    )
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False, primary_key=True)
    call_id: Mapped[str] = mapped_column(String(64), nullable=False)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    delivery_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    delivery_status: Mapped[str | None] = mapped_column(String(16), nullable=True)
    delivery_occurred_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    delivery_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    __table_args__ = (
        UniqueConstraint("reminder_id", "attempt_no", name="uq_reminder_attempt_no"),
        UniqueConstraint("call_id", name="uq_reminder_attempt_call"),
        CheckConstraint("attempt_no BETWEEN 1 AND 3", name="ck_reminder_attempt_no"),
        CheckConstraint(
            "delivery_status IS NULL OR delivery_status IN "
            "('delivered','accepted','declined','offline','expired','failed')",
            name="ck_reminder_attempt_status",
        ),
        CheckConstraint(
            "delivery_reason IS NULL OR delivery_reason IN "
            "('device_offline','user_declined','expired','timeout','transport_error')",
            name="ck_reminder_attempt_reason",
        ),
    )


class CareCallOutbox(Base):
    """E07 Outbox；预留尝试与完整 call.requested.v1 同事务写入。"""

    __tablename__ = "care_call_outbox"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    call_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("reminder_call_attempts.call_id"), nullable=False
    )
    event_body: Mapped[Any] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (UniqueConstraint("call_id", name="uq_care_outbox_call"),)


class CallRecord(Base):
    """真人通话（长者↔护工）元数据：只记事实，不存任何音频。

    一条 call_id 一行：发起时创建 ringing，接听时补 answered_at，
    结束时写 ended_at / duration_ms（服务端计时）。楼栋从 elder 反查，
    用于看板按楼栋授权过滤。
    """

    __tablename__ = "call_records"

    call_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    room_id: Mapped[str] = mapped_column(String(64), nullable=False)
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), nullable=False)
    # staff_id 来自 platform_accounts.actor_id（护工 JWT 主体）；不做外键，
    # 因为账号可能由外部身份源同步，且通话记录要在账号之后仍可审计保留。
    staff_id: Mapped[str] = mapped_column(String(64), nullable=False)
    building_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="ringing")
    end_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    connected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('ringing','accepted','declined','busy','no_answer','connected','ended')",
            name="ck_call_record_status",
        ),
        Index("ix_call_records_room", "room_id"),
        Index("ix_call_records_elder", "elder_id"),
        Index("ix_call_records_staff", "staff_id"),
        Index("ix_call_records_building", "building_id"),
    )


class MedicationPlanChange(Base):
    """E25 用药变更申请；changes 保留显式 null 与省略字段的差别。"""

    __tablename__ = "medication_plan_changes"

    change_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    plan_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("medication_plans.plan_id"), nullable=False
    )
    elder_id: Mapped[str] = mapped_column(String(64), ForeignKey("elders.elder_id"), nullable=False)
    requested_by: Mapped[str] = mapped_column(String(64), nullable=False)
    base_plan_version: Mapped[int] = mapped_column(Integer, nullable=False)
    changes: Mapped[Any] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="pending", default="pending"
    )
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    __table_args__ = (
        CheckConstraint("base_plan_version >= 1", name="ck_plan_change_base_version"),
        CheckConstraint(
            "status IN ('pending','approved','rejected')", name="ck_plan_change_status"
        ),
        # ★ 0008 建的两个索引：变更申请按计划/长者+状态查询，模型补齐避免漂移误判
        Index("ix_plan_changes_plan", "plan_id"),
        Index("ix_plan_changes_elder_status", "elder_id", "status"),
    )


class CareIdempotencyReceipt(Base):
    """写操作幂等回执；申请按 actor+key，目标类写按 target+actor+key 去重。

    两条唯一均为部分索引（0009 修订）：申请回执 target_id 留 NULL 走 actor 口径，
    认领/审批回执 target_id=change_id 走 target 口径；两类互不挤占去重空间。
    """

    __tablename__ = "care_idempotency_receipts"

    receipt_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response: Mapped[Any] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "uq_care_idem_actor_key",
            "operation",
            "actor_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("target_id IS NULL"),
        ),
        Index(
            "uq_care_idem_target_key",
            "operation",
            "target_id",
            "actor_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("target_id IS NOT NULL"),
        ),
    )


class PlatformIdempotencyReceipt(Base):
    """平台域幂等回执：`Idempotency-Key` 重放只回同一结果，不重复产生副作用。

    与 care 的 `care_idempotency_receipts` 分开存：那张表的 `operation / target_id`
    语义与工单的申请/认领审批去重口径绑定（0009 已把它拆成两条部分唯一索引），
    跨域塞进来会把谓词再次搞复杂。这里只做 platform 域的 key → 响应快照。
    """

    __tablename__ = "platform_idempotency_receipts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    response: Mapped[Any] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "operation",
            "actor_id",
            "idempotency_key",
            name="uq_platform_idem_key",
        ),
        Index("ix_platform_idem_actor_created", "actor_id", "created_at"),
    )


# 向量索引：pgvector HNSW + cosine 距离，声纹与长期记忆检索都走它
Index(
    "ix_voiceprints_embedding",
    Voiceprint.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
)
# 同一长者同时只允许一条有效声纹；撤销过的历史行不进这个唯一空间（0010）
Index(
    "uq_voiceprints_elder_active",
    Voiceprint.elder_id,
    unique=True,
    postgresql_where=text("revoked_at IS NULL"),
)
Index(
    "ix_memory_chunks_embedding",
    MemoryChunk.embedding,
    postgresql_using="hnsw",
    postgresql_ops={"embedding": "vector_cosine_ops"},
)
