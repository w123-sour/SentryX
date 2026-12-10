"""Day02 G1 ServicesPort 分发骨架：HTTP 层鉴权后经此进入本域业务。"""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from fastapi import Response

from companion.config import Settings
from companion.contracts.ports import AuthContext, Authorizer
from companion.platform.http import ContractError
from companion.platform.stream import issue_stream_token
from companion.services.api import (
    MediaList,
    MediaProgress,
    OutputFormat,
    PlaybackGrant,
    ReportFilters,
)
from companion.services.report import ReportService
from companion.services.repos import MediaRepo, ProgressRecord, ProgressRepo


class ServicesPort:
    """按公开 operation_id 分发；未实现的 operation 暂抛，由测试驱动逐日补。"""

    def __init__(
        self,
        repo: MediaRepo,
        progress: ProgressRepo | None = None,
        settings: Settings | None = None,
        reports: ReportService | None = None,
        authorizer: Authorizer | None = None,
    ) -> None:
        self._repo = repo
        self._progress = progress if progress is not None else ProgressRepo()
        self._settings = settings if settings is not None else Settings()
        self._reports = reports
        self._authorizer = authorizer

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
            case "check_playable":
                media_id = arguments["media_id"]
                assert isinstance(media_id, str)
                return self._repo.check_playable(media_id)
            case "get_daily_report":
                return await self._get_daily_report(actor, arguments)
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
            filters.elder_id, filters.business_date, actor.binding_version
        )
        if filters.format == "json":
            return report
        audio = self._reports.audio_bytes(filters.elder_id, filters.business_date)
        if audio is None:
            raise ContractError(404, "NOT_FOUND", "该日期暂无摘要音频。")
        return Response(content=audio, media_type="audio/mpeg")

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
