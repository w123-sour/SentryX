"""Day02 G1 ServicesPort 分发骨架：HTTP 层鉴权后经此进入本域业务。"""

from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from fastapi import Response

from companion.config import Settings
from companion.contracts.models import Page
from companion.contracts.ports import AuthContext, Authorizer
from companion.infra.adapters.base import EmbeddingAdapter
from companion.infra.adapters.embedding import EmbeddingError
from companion.platform.api import Listing
from companion.platform.http import ContractError
from companion.platform.stream import issue_stream_token
from companion.services.api import (
    MediaCreate,
    MediaList,
    MediaPatch,
    MediaProgress,
    Memory,
    MemorySearch,
    MemoryWrite,
    OutputFormat,
    PlaybackGrant,
    Preference,
    PreferenceWrite,
    ReportFilters,
)
from companion.services.memory import PreferenceDenied, SupportGateway
from companion.services.notify import NotifyService
from companion.services.report import ReportService
from companion.services.repos import MediaRepo, MemoryStore, ProgressRecord, ProgressRepo


class ServicesPort:
    """按公开 operation_id 分发；未实现的 operation 暂抛，由测试驱动逐日补。"""

    def __init__(
        self,
        repo: MediaRepo,
        progress: ProgressRepo | None = None,
        settings: Settings | None = None,
        reports: ReportService | None = None,
        authorizer: Authorizer | None = None,
        preferences: SupportGateway | None = None,
        memory: MemoryStore | None = None,
        embeddings: EmbeddingAdapter | None = None,
        notifications: NotifyService | None = None,
    ) -> None:
        self._repo = repo
        self._progress = progress if progress is not None else ProgressRepo()
        self._settings = settings if settings is not None else Settings()
        self._reports = reports
        self._authorizer = authorizer
        self._preferences = preferences
        self._memory = memory
        self._embeddings = embeddings
        self._notifications = notifications

    async def execute(
        self, operation: str, actor: AuthContext, arguments: dict[str, object]
    ) -> object:
        match operation:
            case "search_media":
                filters = arguments["filters"]
                assert isinstance(filters, MediaList)
                return self._repo.find(filters)
            case "get_playback":
                return self._get_playback(actor, arguments)
            case "update_media_progress":
                return self._update_progress(actor, arguments)
            case "create_media":
                return self._create_media(actor, arguments)
            case "update_media":
                return self._update_media(actor, arguments)
            case "check_playable":
                media_id = arguments["media_id"]
                assert isinstance(media_id, str)
                return self._repo.check_playable(media_id)
            case "get_daily_report":
                return await self._get_daily_report(actor, arguments)
            case "get_report_audio":
                # F6 直调合同（同 check_playable 先例）：只按键出字节，不做鉴权语义——
                # token 验签与绑定重查由 platform /report-audio 端点侧执行
                elder_id = arguments["elder_id"]
                business_date = arguments["business_date"]
                assert isinstance(elder_id, str)
                assert isinstance(business_date, date)
                if self._reports is None:
                    raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "该功能的服务尚未接入。")
                return self._reports.audio_bytes(elder_id, business_date)
            case "get_preferences":
                return await self._get_preferences(actor, arguments)
            case "remember_preference":
                return await self._remember_preference(actor, arguments)
            case "add_memory":
                return await self._add_memory(actor, arguments)
            case "search_memory":
                return await self._search_memory(actor, arguments)
            case "notify_family":
                return await self._notify_family(actor, arguments)
            case _:
                raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "该功能的服务尚未接入。")

    async def _get_daily_report(self, actor: AuthContext, arguments: dict[str, object]) -> object:
        filters = arguments["filters"]
        assert isinstance(filters, ReportFilters)
        # E20：绑定校验在业务层二次执行——家属只能读自己绑定长者的日报（json/audio 同拒）
        if actor.role == "family" and actor.elder_id != filters.elder_id:
            raise ContractError(403, "FORBIDDEN", "当前身份无权访问此日报。")
        if self._authorizer is not None and not await self._authorizer.authorize(
            actor, "get_daily_report", arguments
        ):
            raise ContractError(403, "FORBIDDEN", "当前身份无权访问此日报。")
        if self._reports is None:
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "该功能的服务尚未接入。")
        report = await self._reports.get_report(
            filters.elder_id,
            filters.business_date,
            actor.binding_version,
            actor_id=actor.actor_id,
        )
        if filters.format == "json":
            return report
        audio = self._reports.audio_bytes(filters.elder_id, filters.business_date)
        if audio is None:
            raise ContractError(404, "NOT_FOUND", "该日期暂无摘要音频。")
        return Response(content=audio, media_type="audio/mpeg")

    async def _notify_family(self, actor: AuthContext, arguments: dict[str, object]) -> object:
        """Day09 供出面（口径①）：模拟微信通知直调，返回七键记录裸 dict。

        口径③严格本人（Day02 工具合同逐字）在业务层二次执行：verified 且
        elder_id 匹配才放行，不单靠 authorizer。授权双闸：本人校验通过后
        NotifyService 内部再经 authorizer 把关。
        """
        elder_id = arguments["elder_id"]
        business_date = arguments["business_date"]
        report_version = arguments["report_version"]
        channel = arguments["channel"]
        assert isinstance(elder_id, str)
        assert isinstance(business_date, date)
        assert isinstance(report_version, int)
        assert isinstance(channel, str)
        if actor.identity_mode != "verified" or actor.elder_id != elder_id:
            raise ContractError(403, "FORBIDDEN", "当前身份无权发送该长者的日报通知。")
        if self._notifications is None:
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "该功能的服务尚未接入。")
        return await self._notifications.notify_family(
            actor, elder_id, business_date, report_version, channel
        )

    @staticmethod
    def _bound_elder(
        actor: AuthContext,
        arguments: dict[str, object],
        message: str = "当前身份无权读写此偏好。",
    ) -> str:
        """业务层二次校验（E20 教训）：路径 elder_id 必须与服务端绑定一致，generic 一律拒。"""
        elder_id = arguments.get("elder_id")
        if (
            actor.identity_mode == "generic"
            or actor.elder_id is None
            or not isinstance(elder_id, str)
            or elder_id != actor.elder_id
        ):
            raise ContractError(403, "FORBIDDEN", message)
        return elder_id

    async def _get_preferences(self, actor: AuthContext, arguments: dict[str, object]) -> object:
        self._bound_elder(actor, arguments)
        if self._preferences is None:
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "该功能的服务尚未接入。")
        filters = arguments["filters"]
        assert isinstance(filters, Listing)
        try:
            records = await self._preferences.get_preferences(actor)
        except PreferenceDenied:
            raise ContractError(403, "FORBIDDEN", "当前身份无权读写此偏好。") from None
        items = [Preference(**record) for record in records]
        window = items[filters.offset : filters.offset + filters.limit]
        return Page[Preference](
            items=window, limit=filters.limit, offset=filters.offset, total=len(items)
        )

    async def _remember_preference(
        self, actor: AuthContext, arguments: dict[str, object]
    ) -> Preference:
        self._bound_elder(actor, arguments)
        if self._preferences is None:
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "该功能的服务尚未接入。")
        body = arguments["body"]
        assert isinstance(body, PreferenceWrite)
        try:
            record = await self._preferences.remember_preference(
                body.key, body.value, body.source_event_id, actor
            )
        except PreferenceDenied:
            raise ContractError(403, "FORBIDDEN", "当前身份无权读写此偏好。") from None
        return Preference(**record)

    async def _add_memory(self, actor: AuthContext, arguments: dict[str, object]) -> Memory:
        elder_id = self._bound_elder(actor, arguments, "当前身份无权读写此记忆。")
        if self._memory is None:
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "该功能的服务尚未接入。")
        body = arguments["body"]
        assert isinstance(body, MemoryWrite)
        embedding = body.embedding
        if embedding is None and self._embeddings is not None:
            # 自动记：未带向量时服务端经 EmbeddingAdapter 生成（Day07 接入）
            try:
                embedding = await self._embeddings.embed(body.content)
            except EmbeddingError:
                raise ContractError(
                    503, "DEPENDENCY_UNAVAILABLE", "记忆向量服务暂时不可用。"
                ) from None
        try:
            record = await self._memory.add(
                elder_id, body.content, category=body.category, embedding=embedding
            )
        except ValueError:
            raise ContractError(422, "VALIDATION_ERROR", "embedding 维度无效。") from None
        return Memory(**asdict(record))

    async def _search_memory(
        self, actor: AuthContext, arguments: dict[str, object]
    ) -> list[Memory]:
        elder_id = self._bound_elder(actor, arguments, "当前身份无权读写此记忆。")
        if self._memory is None:
            raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "该功能的服务尚未接入。")
        body = arguments["body"]
        assert isinstance(body, MemorySearch)
        query_vector = body.embedding
        if query_vector is None:
            # 文本检索（自动回忆）：query/embedding 二选一由 MemorySearch 校验保证
            assert body.query is not None
            if self._embeddings is None:
                raise ContractError(503, "DEPENDENCY_UNAVAILABLE", "该功能的服务尚未接入。")
            try:
                query_vector = await self._embeddings.embed(body.query)
            except EmbeddingError:
                raise ContractError(
                    503, "DEPENDENCY_UNAVAILABLE", "记忆向量服务暂时不可用。"
                ) from None
        try:
            records = await self._memory.search(
                elder_id, query_vector, limit=body.limit, category=body.category
            )
        except ValueError:
            raise ContractError(422, "VALIDATION_ERROR", "embedding 维度无效。") from None
        return [Memory(**asdict(record)) for record in records]

    def _get_playback(
        self, actor: AuthContext, arguments: dict[str, object]
    ) -> Response | PlaybackGrant:
        media_id = arguments["media_id"]
        assert isinstance(media_id, str)
        filters = arguments["filters"]
        assert isinstance(filters, OutputFormat)
        # 设备绑定由每请求的 Bearer 鉴权重查；此处重查资源状态（发布 + 授权缺一不可）
        item = self._repo.get_playable(media_id)
        if item is None:
            raise ContractError(404, "NOT_FOUND", "素材不存在或不可播放。")
        if filters.format == "audio":
            payload = self._repo.asset_bytes(media_id)
            if payload is None:
                raise ContractError(404, "NOT_FOUND", "该素材暂无可播放的内容。")
            return Response(content=payload, media_type="audio/wav")
        session_id = uuid4().hex
        token = issue_stream_token(
            item.media_id,
            actor.device_id or actor.actor_id,
            session_id,
            stream_jwt_secret=self._settings.stream_jwt_secret,
            stream_jwt_ttl_seconds=self._settings.stream_jwt_ttl_seconds,
            jwt_algorithm=self._settings.jwt_algorithm,
        )
        return PlaybackGrant(
            media_id=item.media_id,
            playback_session_id=session_id,
            playback_url=f"/stream/{item.media_id}?token={token}",
            expires_at=datetime.now(UTC) + timedelta(minutes=15),
            content_type="audio/wav",
        )

    def _create_media(self, actor: AuthContext, arguments: dict[str, object]) -> object:
        body = arguments["body"]
        assert isinstance(body, MediaCreate)
        if actor.role != "operator":
            raise ContractError(403, "FORBIDDEN", "仅运营角色可维护素材。")
        return self._repo.create(body)

    def _update_media(self, actor: AuthContext, arguments: dict[str, object]) -> object:
        body = arguments["body"]
        assert isinstance(body, MediaPatch)
        media_id = arguments["media_id"]
        assert isinstance(media_id, str)
        if actor.role != "operator":
            raise ContractError(403, "FORBIDDEN", "仅运营角色可维护素材。")
        item, outcome = self._repo.update(media_id, body)
        if outcome == "missing":
            raise ContractError(404, "NOT_FOUND", "素材不存在，不能发布。")
        if outcome == "stale":
            raise ContractError(409, "STATE_CONFLICT", "素材已被更新，请重新取版本后再试。")
        return item

    def _update_progress(self, actor: AuthContext, arguments: dict[str, object]) -> MediaProgress:
        body = arguments["body"]
        assert isinstance(body, MediaProgress)
        media_id = arguments["media_id"]
        assert isinstance(media_id, str)
        if actor.identity_mode == "generic":
            raise ContractError(403, "FORBIDDEN", "通用模式不保存个人播放进度。")
        item = self._repo.get_playable(media_id)
        if item is None:
            raise ContractError(404, "NOT_FOUND", "素材不存在或不可播放。")
        if body.position_seconds > item.duration_seconds:
            raise ContractError(422, "VALIDATION_ERROR", "播放位置超过素材时长。")
        record, outcome = self._progress.put(
            ProgressRecord(
                playback_session_id=body.playback_session_id,
                media_id=media_id,
                position_seconds=body.position_seconds,
                sequence=body.sequence,
            )
        )
        if outcome == "conflict":
            raise ContractError(409, "IDEMPOTENCY_CONFLICT", "同一序号的进度载荷不一致。")
        return MediaProgress(
            playback_session_id=record.playback_session_id,
            position_seconds=record.position_seconds,
            sequence=record.sequence,
        )
