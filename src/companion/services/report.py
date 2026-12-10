"""Day04/05 家属日报：DailyFact 脱敏摘要与语音生成，按 (elder_id, business_date) 存一条。"""

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

import jwt

from companion.config import Settings
from companion.infra.adapters.base import TtsAdapter
from companion.services.api import DailyReport

# 日报语音默认音色（Edge-TTS 云端；进程内不启语音模型，硬规则1）
DEFAULT_VOICE_ID = "zh-CN-XiaoxiaoNeural"


class DailyFactsGateway(Protocol):
    """成员 3 CareGateway.daily_facts 直调合同（Day07 联调）：只按合同四键取事实。"""

    async def daily_facts(
        self, elder_id: str, business_date: date
    ) -> Sequence[Mapping[str, object]]: ...


def build_summary(facts: Sequence[Mapping[str, object]]) -> str:
    """脱敏摘要：只取条数与 summary_fragment，绝不读 source_id/occurred_at/其他原始字段。"""
    fragments = "".join(str(fact["summary_fragment"]) for fact in facts)
    return f"今日有 {len(facts)} 条生活记录。{fragments}"


def issue_report_audio_token(
    elder_id: str,
    business_date: date,
    binding_version: int | None,
    *,
    stream_jwt_secret: str,
    stream_jwt_ttl_seconds: int = 600,
    jwt_algorithm: str = "HS256",
) -> str:
    """日报音频短寿命 token（口径1，机制六钉同 platform /stream）。

    token 只证身份不授内容权，端点每请求重查绑定，解绑/过期即失效；
    签发暂在 services 侧实现，`<audio src>` 直连的验签接缝待成员1回签后归位 platform。
    """
    now = datetime.now(UTC)
    payload = {
        "elder_id": elder_id,
        "business_date": business_date.isoformat(),
        "binding_version": binding_version,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=stream_jwt_ttl_seconds)).timestamp()),
        "iss": "companion-platform",
        "aud": "report-audio",
    }
    return jwt.encode(payload, stream_jwt_secret, algorithm=jwt_algorithm)


class DailyReportRepo:
    """按 (elder_id, business_date) 存一条有效日报；重生成收敛到同一条。"""

    def __init__(self) -> None:
        self._reports: dict[tuple[str, date], DailyReport] = {}

    def get(self, elder_id: str, business_date: date) -> DailyReport | None:
        return self._reports.get((elder_id, business_date))

    def save(self, report: DailyReport) -> DailyReport:
        self._reports[(report.elder_id, report.business_date)] = report
        return report


class ReportService:
    """日报生成：无事实 → empty 三无；有事实 → ready 脱敏摘要，TTS 失败降级纯文字。"""

    def __init__(
        self,
        repo: DailyReportRepo,
        care: DailyFactsGateway,
        tts: TtsAdapter | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._repo = repo
        self._care = care
        self._tts = tts
        self._settings = settings if settings is not None else Settings()
        self._audio: dict[tuple[str, date], bytes] = {}

    async def get_report(
        self, elder_id: str, business_date: date, binding_version: int | None = None
    ) -> DailyReport:
        stored = self._repo.get(elder_id, business_date)
        if stored is not None:
            return stored
        facts = await self._care.daily_facts(elder_id, business_date)
        if not facts:
            # 空态彻底三无（含不带生成时间），对齐 Day01 冻结样例
            report = DailyReport(
                elder_id=elder_id,
                business_date=business_date,
                status="empty",
            )
            return self._repo.save(report)
        summary = build_summary(facts)
        audio_url = await self._synthesize(elder_id, business_date, binding_version, summary)
        report = DailyReport(
            elder_id=elder_id,
            business_date=business_date,
            status="ready",
            summary=summary,
            updated_at=datetime.now(UTC),
            audio_url=audio_url,
            report_version=1,
        )
        return self._repo.save(report)

    def audio_bytes(self, elder_id: str, business_date: date) -> bytes | None:
        return self._audio.get((elder_id, business_date))

    async def _synthesize(
        self,
        elder_id: str,
        business_date: date,
        binding_version: int | None,
        summary: str,
    ) -> str | None:
        """合成日报语音；送入 TTS 的只能是脱敏摘要，云端失败降级纯文字（不虚假完成）。"""
        if self._tts is None:
            return None
        try:
            audio = await self._tts.synthesize(summary, voice_id=DEFAULT_VOICE_ID)
        except Exception:
            return None
        self._audio[(elder_id, business_date)] = audio
        token = issue_report_audio_token(
            elder_id,
            business_date,
            binding_version,
            stream_jwt_secret=self._settings.stream_jwt_secret,
            stream_jwt_ttl_seconds=self._settings.stream_jwt_ttl_seconds,
            jwt_algorithm=self._settings.jwt_algorithm,
        )
        return (
            f"/api/v1/family/reports/daily?elder_id={elder_id}"
            f"&business_date={business_date.isoformat()}&format=audio&token={token}"
        )
