"""Day04/05 家属日报：DailyFact 脱敏摘要与语音生成，按 (elder_id, business_date) 存一条。"""

from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from hashlib import sha256
from typing import Protocol

from companion.config import Settings
from companion.infra.adapters.base import TtsAdapter
from companion.platform.stream import issue_report_audio_token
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
    prefix = f"今日有 {len(facts)} 条生活记录。"
    fragments = [str(fact["summary_fragment"]) for fact in facts]
    summary = prefix + "".join(fragments)
    if len(summary) <= 1000:  # DailyReport.summary 的 Text 上限
        return summary
    # 真实记录较多时按同类话术计数，避免截掉后面的跟进事项。
    grouped = "".join(
        fragment if count == 1 else f"{fragment.rstrip('。')}（{count}条）。"
        for fragment, count in Counter(fragments).items()
    )
    return prefix + grouped if len(prefix + grouped) <= 1000 else prefix


def fact_fingerprint(facts: Sequence[Mapping[str, object]]) -> str:
    """事实指纹（2026-12-11 口径）：四字段全参与，按 source_id 排序后 SHA256。

    与 build_summary 的零读取红线互不影响：摘要只读条数与片段，指纹独立读全四键。
    """
    rows = [
        "|".join(
            str(fact[name]) for name in ("source_id", "kind", "occurred_at", "summary_fragment")
        )
        for fact in sorted(facts, key=lambda fact: str(fact["source_id"]))
    ]
    return sha256("\n".join(rows).encode("utf-8")).hexdigest()


class DailyReportStore(Protocol):
    """日报仓储契约（内存/SQL 双实现同契约）：指纹与日报同键存取，不进公开 DTO。"""

    async def get(self, elder_id: str, business_date: date) -> DailyReport | None: ...

    async def fingerprint_of(self, elder_id: str, business_date: date) -> str | None: ...

    async def save(self, report: DailyReport, *, fingerprint: str) -> DailyReport: ...


class DailyReportRepo:
    """按 (elder_id, business_date) 存一条有效日报；重生成收敛到同一条（内存版）。"""

    def __init__(self) -> None:
        self._reports: dict[tuple[str, date], DailyReport] = {}
        self._fingerprints: dict[tuple[str, date], str] = {}

    async def get(self, elder_id: str, business_date: date) -> DailyReport | None:
        return self._reports.get((elder_id, business_date))

    async def fingerprint_of(self, elder_id: str, business_date: date) -> str | None:
        return self._fingerprints.get((elder_id, business_date))

    async def save(self, report: DailyReport, *, fingerprint: str) -> DailyReport:
        key = (report.elder_id, report.business_date)
        self._reports[key] = report
        self._fingerprints[key] = fingerprint
        return report


class ReportService:
    """日报生成：无事实 → empty 三无；有事实 → ready 脱敏摘要，TTS 失败降级纯文字。

    指纹收敛（Day06）：重放比对事实指纹，相同不升版本不重合成不重复触达；
    事实变化 → report_version +1、旧音频作废重合成（补音频不升版口径不变）。
    """

    def __init__(
        self,
        repo: DailyReportStore,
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
        self,
        elder_id: str,
        business_date: date,
        binding_version: int | None = None,
        actor_id: str = "",
    ) -> DailyReport:
        facts = await self._care.daily_facts(elder_id, business_date)
        fingerprint = fact_fingerprint(facts)
        stored = await self._repo.get(elder_id, business_date)
        if (
            stored is not None
            and await self._repo.fingerprint_of(elder_id, business_date) == fingerprint
        ):
            return await self._restore_audio(stored, binding_version, actor_id)
        key = (elder_id, business_date)
        self._audio.pop(key, None)  # 事实已变，旧音频一律作废
        if not facts:
            # 空态彻底三无（含不带生成时间），对齐 Day01 冻结样例
            report = DailyReport(
                elder_id=elder_id,
                business_date=business_date,
                status="empty",
            )
            return await self._repo.save(report, fingerprint=fingerprint)
        prior_version = stored.report_version if stored is not None and stored.report_version else 0
        summary = build_summary(facts)
        audio_url = await self._synthesize(
            elder_id, business_date, binding_version, summary, actor_id
        )
        report = DailyReport(
            elder_id=elder_id,
            business_date=business_date,
            status="ready",
            summary=summary,
            updated_at=datetime.now(UTC),
            audio_url=audio_url,
            report_version=prior_version + 1,
        )
        return await self._repo.save(report, fingerprint=fingerprint)

    async def _restore_audio(
        self,
        stored: DailyReport,
        binding_version: int | None,
        actor_id: str,
    ) -> DailyReport:
        """同指纹直取存量日报；但曾有音频而字节缺失（如进程重启、SQL 仓储跨进程）
        → 补合成恢复音频，**不升版本**（"补音频不升版"冻结口径）。
        当初降级纯文字（audio_url 为空）的维持降级，不反复打 TTS。"""
        key = (stored.elder_id, stored.business_date)
        if stored.status != "ready" or stored.audio_url is None or key in self._audio:
            return stored
        audio_url = await self._synthesize(
            stored.elder_id, stored.business_date, binding_version, stored.summary or "", actor_id
        )
        if audio_url is None:
            return stored
        restored = stored.model_copy(update={"audio_url": audio_url})
        prior_fp = await self._repo.fingerprint_of(stored.elder_id, stored.business_date)
        return await self._repo.save(restored, fingerprint=prior_fp or "")

    def audio_bytes(self, elder_id: str, business_date: date) -> bytes | None:
        """直调合同（消费方：platform /report-audio 端点，PR#94 回签按位置参数直调本方法）。
        返回该日期日报音频字节；None = 暂无摘要音频（端点映射 404）。
        签名与语义即合同——变更须走口径变更三件套并通知成员1端点同步。"""
        return self._audio.get((elder_id, business_date))

    async def _synthesize(
        self,
        elder_id: str,
        business_date: date,
        binding_version: int | None,
        summary: str,
        actor_id: str = "",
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
            actor_id=actor_id,
            binding_version=binding_version,
            stream_jwt_secret=self._settings.stream_jwt_secret,
            stream_jwt_ttl_seconds=self._settings.stream_jwt_ttl_seconds,
            jwt_algorithm=self._settings.jwt_algorithm,
        )
        # 口径（F6，2026-12-11 裁决 A）：audio_url 指向 platform 公开验签端点 /report-audio
        # （同 /stream 模式）；旧形态 /api/v1/...&format=audio&token= 作废——expose 层要 Bearer，
        # <audio src> 直连无法携带，家属点必失败
        return f"/report-audio/{elder_id}?business_date={business_date.isoformat()}&token={token}"
