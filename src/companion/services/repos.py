"""Day02 G1 内存仓储 + Day06 绿3 正式仓储：只存本域数据，不触碰其他域的表。"""

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Literal, Protocol, cast
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.contracts.models import Page
from companion.domain.models import DailyReport as DailyReportRow
from companion.domain.models import MemoryChunk as MemoryChunkRow
from companion.domain.models import Preference as PreferenceRow
from companion.security.auth import IdentityType
from companion.security.guards import RuntimeContext, scoped_memory_query
from companion.services.api import DailyReport, Media, MediaCreate, MediaList, MediaPatch


class MediaRepo:
    """教学片库内存仓储：检索只回 published 且授权有效，先过滤再计数。"""

    def __init__(
        self,
        items: Iterable[Media] = (),
        revoked_licenses: Iterable[str] = (),
        assets: Mapping[str, bytes] | None = None,
        asset_refs: Mapping[str, str] | None = None,
    ) -> None:
        self._items = list(items)
        self._revoked = set(revoked_licenses)
        self._assets = dict(assets or {})
        self._asset_refs = dict(asset_refs or {})
        self._next_id = 0

    def create(self, body: MediaCreate) -> Media:
        """operator 运营新建：version=1、默认 draft，media_id 应用侧生成。"""
        self._next_id += 1
        media = Media(
            **body.model_dump(exclude={"asset_ref"}),
            media_id=f"media_{self._next_id}",
            version=1,
        )
        self._items.append(media)
        self._asset_refs[media.media_id] = body.asset_ref
        return media

    def update(self, media_id: str, change: MediaPatch) -> tuple[Media | None, str]:
        """乐观锁 patch：返回 (素材, stored/missing/stale)。
        过期 expected_version 一律 stale 不覆盖新版本；未知素材 missing（不能发布）。"""
        for index, item in enumerate(self._items):
            if item.media_id != media_id:
                continue
            if change.expected_version != item.version:
                return item, "stale"
            changes = change.model_dump(exclude_unset=True, exclude={"expected_version"})
            updated = item.model_copy(update={**changes, "version": item.version + 1})
            self._items[index] = updated
            if changes.get("asset_ref"):
                self._asset_refs[media_id] = str(changes["asset_ref"])
            return updated, "stored"
        return None, "missing"

    def _playable(self, item: Media) -> bool:
        """发布状态与授权双重过滤，缺一不可。"""
        return item.status == "published" and item.license_ref not in self._revoked

    def _matches(self, item: Media, filters: MediaList) -> bool:
        return (
            self._playable(item)
            and (filters.media_type is None or item.media_type == filters.media_type)
            and (filters.genre is None or item.genre == filters.genre)
            and (filters.era is None or item.era == filters.era)
            and (filters.q is None or filters.q in item.title)
        )

    def find(self, filters: MediaList) -> Page[Media]:
        matched = [item for item in self._items if self._matches(item, filters)]
        total = len(matched)
        window = matched[filters.offset : filters.offset + filters.limit]
        return Page[Media](items=window, limit=filters.limit, offset=filters.offset, total=total)

    def get_playable(self, media_id: str) -> Media | None:
        """取可播放素材；draft/disabled/授权失效一律取不到。"""
        for item in self._items:
            if item.media_id == media_id and self._playable(item):
                return item
        return None

    def _asset_available(self, media_id: str, asset_ref: str) -> bool:
        """资产存在性（E18 红线：资产缺失=不可播，绝不冒充可播）。

        内存字节在（测试夹具形态）或 `public/` 下真实文件在（生产形态，
        路径锚定项目根，PR#41 教训：Path("public") 依赖 CWD 会漂移）。
        """
        if media_id in self._assets:
            return True
        return (Path(__file__).resolve().parents[3] / "public" / asset_ref).is_file()

    def check_playable(self, media_id: str) -> dict[str, object] | None:
        """check_playable 直调合同（platform /stream 端点消费）：None = 当前不可播（任意原因，
        含 draft/disabled/授权撤销/资产缺失），返回记录 = 当前可播。
        键封闭五个，与 mock 双侧守卫对齐；`asset_ref` 为 `public/` 下真实文件名
        （PR#37 约定：端点据此读文件，无 fallback）。
        """
        item = self.get_playable(media_id)
        asset_ref = self._asset_refs.get(media_id)
        if item is None or not asset_ref or not self._asset_available(media_id, asset_ref):
            return None
        return {
            "media_id": item.media_id,
            "status": item.status,
            "license_ref": item.license_ref,
            "asset_ref": asset_ref,
            "content_type": "video/mp4",
        }

    def asset_bytes(self, media_id: str) -> bytes | None:
        return self._assets.get(media_id)


@dataclass
class ProgressRecord:
    """一条播放进度；按 (playback_session_id, media_id) 保最新序号。"""

    playback_session_id: str
    media_id: str
    position_seconds: float
    sequence: int


class ProgressRepo:
    """播放进度内存仓储：同序号同载荷幂等、逆序忽略、同序号异载荷冲突。"""

    def __init__(self) -> None:
        self._records: dict[tuple[str, str], ProgressRecord] = {}

    def put(self, record: ProgressRecord) -> tuple[ProgressRecord, str]:
        """返回 (生效记录, stored/idempotent/ignored/conflict)。"""
        key = (record.playback_session_id, record.media_id)
        current = self._records.get(key)
        if current is None or record.sequence > current.sequence:
            self._records[key] = record
            return record, "stored"
        if record.sequence == current.sequence:
            if record.position_seconds == current.position_seconds:
                return current, "idempotent"
            return current, "conflict"
        return current, "ignored"


@dataclass
class PreferenceRecord:
    """低敏偏好一条记录；对内保留来源与替代关系，对外只暴露五键。"""

    preference_id: str
    elder_id: str
    key: str
    value: str
    source_event_id: str
    status: str = "active"
    superseded_by: str | None = None

    def public(self) -> dict[str, object]:
        return {
            "elder_id": self.elder_id,
            "key": self.key,
            "value": self.value,
            "status": self.status,
            "source_event_id": self.source_event_id,
        }


class PreferenceStore(Protocol):
    """偏好仓储直调合同：内存与 DB 正式实现共用同一异步接口（Day06 绿3）。"""

    async def remember(
        self, elder_id: str, key: str, value: str, source_event_id: str
    ) -> dict[str, object]: ...

    async def list_active(self, elder_id: str) -> list[dict[str, object]]: ...

    async def records(self) -> list[PreferenceRecord]: ...


class PreferenceRepo:
    """低敏偏好内存仓储：同 elder+key 唯一 active，同源重试幂等不重复插入。"""

    def __init__(self) -> None:
        self._records: list[PreferenceRecord] = []
        self._next_id = 1

    async def remember(
        self, elder_id: str, key: str, value: str, source_event_id: str
    ) -> dict[str, object]:
        for record in self._records:
            if record.elder_id == elder_id and record.source_event_id == source_event_id:
                return record.public()
        new_id = f"pref_{self._next_id}"
        self._next_id += 1
        for record in self._records:
            if record.elder_id == elder_id and record.key == key and record.status == "active":
                record.status = "superseded"
                record.superseded_by = new_id
        self._records.append(
            PreferenceRecord(
                preference_id=new_id,
                elder_id=elder_id,
                key=key,
                value=value,
                source_event_id=source_event_id,
            )
        )
        return self._records[-1].public()

    async def list_active(self, elder_id: str) -> list[dict[str, object]]:
        return [
            record.public()
            for record in self._records
            if record.elder_id == elder_id and record.status == "active"
        ]

    async def records(self) -> list[PreferenceRecord]:
        """对内审计面：保留来源与替代关系（superseded 链）供守护测试核对。"""
        return list(self._records)


def _preference_public(row: PreferenceRow) -> dict[str, object]:
    return {
        "elder_id": row.elder_id,
        "key": row.key,
        "value": row.value,
        "status": row.status,
        "source_event_id": row.source_event_id,
    }


class SqlPreferenceRepo:
    """正式仓储（Day06 绿3）：照 SqlPlatformRepository(factory) 模式接入 preferences 表。

    ORM 单一事实源（domain.models.Preference / 0006 迁移，不自建表不动别人的表）。
    写入顺序"先改旧 → 插新"：`uq_preferences_active` 部分索引无延迟语义，
    旧项 UPDATE 必须先执行让位；`superseded_by` 延迟外键放行前向引用、提交时校验
    （2026-12-08 迁移回签红线）。
    """

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def remember(
        self, elder_id: str, key: str, value: str, source_event_id: str
    ) -> dict[str, object]:
        async with self._factory() as session:
            async with session.begin():
                existing = await session.scalar(
                    select(PreferenceRow).where(
                        PreferenceRow.elder_id == elder_id,
                        PreferenceRow.source_event_id == source_event_id,
                    )
                )
                if existing is not None:
                    return _preference_public(existing)
                new_id = f"pref_{uuid4().hex}"
                await session.execute(
                    update(PreferenceRow)
                    .where(
                        PreferenceRow.elder_id == elder_id,
                        PreferenceRow.key == key,
                        PreferenceRow.status == "active",
                    )
                    .values(status="superseded", superseded_by=new_id)
                )
                row = PreferenceRow(
                    preference_id=new_id,
                    elder_id=elder_id,
                    key=key,
                    value=value,
                    status="active",
                    source_event_id=source_event_id,
                )
                session.add(row)
                result = _preference_public(row)
            return result

    async def list_active(self, elder_id: str) -> list[dict[str, object]]:
        async with self._factory() as session:
            rows = (
                await session.scalars(
                    select(PreferenceRow)
                    .where(
                        PreferenceRow.elder_id == elder_id,
                        PreferenceRow.status == "active",
                    )
                    .order_by(PreferenceRow.created_at, PreferenceRow.preference_id)
                )
            ).all()
            return [_preference_public(row) for row in rows]

    async def records(self) -> list[PreferenceRecord]:
        """对内审计面：保留来源与替代关系（superseded 链）供守护测试核对。"""
        async with self._factory() as session:
            rows = (
                await session.scalars(
                    select(PreferenceRow).order_by(
                        PreferenceRow.created_at, PreferenceRow.preference_id
                    )
                )
            ).all()
            return [
                PreferenceRecord(
                    preference_id=row.preference_id,
                    elder_id=row.elder_id,
                    key=row.key,
                    value=row.value,
                    source_event_id=row.source_event_id or "",
                    status=row.status,
                    superseded_by=row.superseded_by,
                )
                for row in rows
            ]


def _report_public(row: DailyReportRow) -> DailyReport:
    """行 → 公开 DTO：空态出入库三无（updated_at 也不带），对齐 Day01 冻结口径。"""
    return DailyReport(
        elder_id=row.elder_id,
        business_date=row.business_date,
        status=cast(Literal["ready", "empty"], row.status),
        summary=row.summary,
        updated_at=None if row.status == "empty" else row.updated_at,
        audio_url=row.audio_url,
        report_version=row.report_version,
    )


class SqlDailyReportRepo:
    """正式仓储（Day06 绿3）：daily_reports 表（0006 schema + 0012 facts_fingerprint 列）。

    ORM 单一事实源（domain.models.DailyReport，不自建表不动别人的表）；
    接口与内存版 DailyReportStore 同契约，同 (elder_id, business_date) upsert
    收敛一条（uq_daily_reports_elder_date）。指纹与日报同键存取，不进公开 DTO。
    """

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def get(self, elder_id: str, business_date: date) -> DailyReport | None:
        async with self._factory() as session:
            row = await session.scalar(
                select(DailyReportRow).where(
                    DailyReportRow.elder_id == elder_id,
                    DailyReportRow.business_date == business_date,
                )
            )
            return _report_public(row) if row is not None else None

    async def fingerprint_of(self, elder_id: str, business_date: date) -> str | None:
        async with self._factory() as session:
            return await session.scalar(
                select(DailyReportRow.facts_fingerprint).where(
                    DailyReportRow.elder_id == elder_id,
                    DailyReportRow.business_date == business_date,
                )
            )

    async def save(self, report: DailyReport, *, fingerprint: str) -> DailyReport:
        async with self._factory() as session:
            async with session.begin():
                row = await session.scalar(
                    select(DailyReportRow).where(
                        DailyReportRow.elder_id == report.elder_id,
                        DailyReportRow.business_date == report.business_date,
                    )
                )
                if row is None:
                    row = DailyReportRow(
                        report_id=f"report_{uuid4().hex}",
                        elder_id=report.elder_id,
                        business_date=report.business_date,
                        status=report.status,
                    )
                    session.add(row)
                row.status = report.status
                row.summary = report.summary
                row.audio_url = report.audio_url
                row.report_version = report.report_version
                row.facts_fingerprint = fingerprint
                row.updated_at = report.updated_at or datetime.now(UTC)
            return report


# ---------------------------------------------------------------------------
# 长期记忆仓储（2026-12-13 冻结）：memory_chunks 表（0001 迁移 schema）。
# 记录形状封闭五字段，embedding 不进记录（存储内政）；一切读取硬带 elder_id
# （AGENTS.md 闸门二记忆隔离）；向量 1024 维（Vector(1024) 列），内存/SQL 同契约。
# ---------------------------------------------------------------------------

MEMORY_EMBEDDING_DIM = 1024


@dataclass(frozen=True)
class MemoryRecord:
    """长期记忆一条记录；形状封闭五字段，embedding 不进记录（存储内政）。"""

    chunk_id: str
    elder_id: str
    content: str
    category: str | None
    created_at: datetime


class MemoryStore(Protocol):
    """长期记忆仓储直调合同：内存与 DB 正式实现共用同一异步接口（裸值不包信封）。"""

    async def add(
        self,
        elder_id: str,
        content: str,
        *,
        category: str | None = None,
        embedding: Sequence[float] | None = None,
    ) -> MemoryRecord: ...

    async def list_all(
        self, elder_id: str, *, category: str | None = None
    ) -> list[MemoryRecord]: ...

    async def search(
        self,
        elder_id: str,
        embedding: Sequence[float],
        *,
        limit: int = 5,
        category: str | None = None,
    ) -> list[MemoryRecord]: ...


def _check_dim(embedding: Sequence[float] | None) -> None:
    """1024 维红线：向量维度不符抛 ValueError（两实现同契约）。"""
    if embedding is not None and len(embedding) != MEMORY_EMBEDDING_DIM:
        raise ValueError(f"embedding 必须是 {MEMORY_EMBEDDING_DIM} 维向量")


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    return dot / (math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b)))


class MemoryRepo:
    """长期记忆内存仓储：追加写入、按人召回、余弦检索；与 SqlMemoryRepo 同契约。"""

    def __init__(self) -> None:
        self._entries: list[tuple[MemoryRecord, list[float] | None]] = []

    async def add(
        self,
        elder_id: str,
        content: str,
        *,
        category: str | None = None,
        embedding: Sequence[float] | None = None,
    ) -> MemoryRecord:
        _check_dim(embedding)
        record = MemoryRecord(
            chunk_id=f"chunk_{uuid4().hex}",
            elder_id=elder_id,
            content=content,
            category=category,
            created_at=datetime.now(UTC),
        )
        self._entries.append((record, None if embedding is None else list(embedding)))
        return record

    async def list_all(self, elder_id: str, *, category: str | None = None) -> list[MemoryRecord]:
        matched = [
            record
            for record, _ in self._entries
            if record.elder_id == elder_id and (category is None or record.category == category)
        ]
        return sorted(matched, key=lambda r: (r.created_at, r.chunk_id))

    async def search(
        self,
        elder_id: str,
        embedding: Sequence[float],
        *,
        limit: int = 5,
        category: str | None = None,
    ) -> list[MemoryRecord]:
        _check_dim(embedding)
        query = list(embedding)
        scored: list[tuple[float, MemoryRecord]] = []
        for record, stored in self._entries:
            if record.elder_id != elder_id or stored is None:
                continue
            if category is not None and record.category != category:
                continue
            scored.append((_cosine_similarity(query, stored), record))
        # 与 pgvector cosine_distance 升序同序：相似度降序，同分按 chunk_id 稳定
        scored.sort(key=lambda item: (-item[0], item[1].chunk_id))
        return [record for _, record in scored[:limit]]


def _memory_public(row: MemoryChunkRow) -> MemoryRecord:
    return MemoryRecord(
        chunk_id=row.chunk_id,
        elder_id=row.elder_id,
        content=row.content,
        category=row.category,
        created_at=row.created_at,
    )


def _memory_scope(elder_id: str) -> RuntimeContext:
    """记忆检索 WHERE 条件经 scoped_memory_query 单一事实源收口（裁决点3）。

    隔离红线（AGENTS.md 闸门二）不在仓储里自拼 SQL——由 security/guards
    的 scoped_memory_query 统一注入 `WHERE elder_id = :elder`，
    无 elder_id 由守卫抛 GuardViolation(403)。
    """
    return RuntimeContext(
        identity_type=IdentityType.DEVICE, subject="memory_repo", elder_id=elder_id
    )


class SqlMemoryRepo:
    """长期记忆正式仓储：memory_chunks 表（0001 迁移 schema，hnsw vector_cosine_ops 索引）。

    ORM 单一事实源（domain.models.MemoryChunk，不自建表不动别人的表）；
    检索按 pgvector cosine_distance 升序（等价相似度降序），NULL 向量行不参与；
    一切读取经 scoped_memory_query 硬带 elder_id（闸门二记忆隔离单一事实源）。
    """

    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    async def add(
        self,
        elder_id: str,
        content: str,
        *,
        category: str | None = None,
        embedding: Sequence[float] | None = None,
    ) -> MemoryRecord:
        _check_dim(embedding)
        record = MemoryRecord(
            chunk_id=f"chunk_{uuid4().hex}",
            elder_id=elder_id,
            content=content,
            category=category,
            created_at=datetime.now(UTC),
        )
        async with self._factory() as session, session.begin():
            session.add(
                MemoryChunkRow(
                    chunk_id=record.chunk_id,
                    elder_id=record.elder_id,
                    content=record.content,
                    category=record.category,
                    embedding=None if embedding is None else list(embedding),
                    created_at=record.created_at,
                )
            )
        return record

    async def list_all(self, elder_id: str, *, category: str | None = None) -> list[MemoryRecord]:
        stmt = scoped_memory_query(select(MemoryChunkRow), _memory_scope(elder_id))
        if category is not None:
            stmt = stmt.where(MemoryChunkRow.category == category)
        stmt = stmt.order_by(MemoryChunkRow.created_at, MemoryChunkRow.chunk_id)
        async with self._factory() as session:
            rows = (await session.scalars(stmt)).all()
            return [_memory_public(row) for row in rows]

    async def search(
        self,
        elder_id: str,
        embedding: Sequence[float],
        *,
        limit: int = 5,
        category: str | None = None,
    ) -> list[MemoryRecord]:
        _check_dim(embedding)
        stmt = scoped_memory_query(select(MemoryChunkRow), _memory_scope(elder_id)).where(
            MemoryChunkRow.embedding.is_not(None),
        )
        if category is not None:
            stmt = stmt.where(MemoryChunkRow.category == category)
        stmt = stmt.order_by(
            MemoryChunkRow.embedding.cosine_distance(list(embedding)),
            MemoryChunkRow.chunk_id,
        ).limit(limit)
        async with self._factory() as session:
            rows = (await session.scalars(stmt)).all()
            return [_memory_public(row) for row in rows]
