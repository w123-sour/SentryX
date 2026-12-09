"""Day04 家属日报：从成员 3 合同的 DailyFact 生成脱敏摘要，按 (elder_id, business_date) 存一条。"""

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Protocol

from companion.services.api import DailyReport


class DailyFactsGateway(Protocol):
    """成员 3 CareGateway.daily_facts 直调合同（Day07 联调）：只按合同四键取事实。"""

    async def daily_facts(
        self, elder_id: str, business_date: date
    ) -> Sequence[Mapping[str, object]]: ...


def build_summary(facts: Sequence[Mapping[str, object]]) -> str:
    """脱敏摘要：只取条数与 summary_fragment，绝不读 source_id/occurred_at/其他原始字段。"""
    fragments = "".join(str(fact["summary_fragment"]) for fact in facts)
    return f"今日有 {len(facts)} 条生活记录。{fragments}"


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
    """日报生成：无事实 → empty 三无；有事实 → ready 脱敏摘要，禁止虚假数据。"""

    def __init__(self, repo: DailyReportRepo, care: DailyFactsGateway) -> None:
        self._repo = repo
        self._care = care

    async def get_report(self, elder_id: str, business_date: date) -> DailyReport:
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
        else:
            report = DailyReport(
                elder_id=elder_id,
                business_date=business_date,
                status="ready",
                summary=build_summary(facts),
                updated_at=datetime.now(UTC),
                report_version=1,
            )
        return self._repo.save(report)
