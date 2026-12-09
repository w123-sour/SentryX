"""Day01 日报事实夹具：成员 3 合同字段的两组样本，与 DailyReport 校验器自洽。"""

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from companion.services.api import DailyReport

# 沿用 contracts/fixtures/http.examples.json 已有值
ELDER_ID = "elder_demo_a"
DATE_WITH_FACTS = date(2026, 12, 7)  # "2026-12-07"：有事实 → 对应 ready
DATE_EMPTY = date(2026, 12, 1)  # "2026-12-01"：事实为空 → 对应 empty

# 成员 3 的 DailyFact 合同字段（不读他的 ORM/数据库，只按合同字段构造）
FACT_FIELDS = {"source_id", "kind", "occurred_at", "summary_fragment"}
# kind 枚举已冻结：medication / health / follow_up，禁止再引入 meal、activity 等旧值
FACT_KINDS = {"medication", "health", "follow_up"}
# occurred_at 必须带时区，序列化统一用 UTC（Z）；business_date 边界按 Asia/Shanghai 划
# 值与 contracts/fixtures/care.day01.json 的 daily_facts / daily_facts_empty 段逐字段对齐
# （成员 3 修订提交 49b3cc5，即他口头说的 83047fb），Day07 联调直接做 diff
DAILY_FACTS: dict[date, list[dict[str, str]]] = {
    DATE_WITH_FACTS: [
        {
            "source_id": "reminder_demo_01",
            "kind": "medication",
            "occurred_at": "2026-12-07T00:01:00Z",  # 北京时间 08:01
            "summary_fragment": "长者自述已服。",
        },
        {
            "source_id": "health_demo_01",
            "kind": "health",
            "occurred_at": "2026-12-07T11:00:00Z",  # 北京时间 19:00
            "summary_fragment": "已完成健康自报，部分项目缺项。",
        },
        {
            "source_id": "follow_up_demo_01",
            "kind": "follow_up",
            "occurred_at": "2026-12-07T12:00:00Z",  # 北京时间 20:00
            "summary_fragment": "护工已完成人工跟进。",
        },
    ],
    DATE_EMPTY: [],
}


def test_daily_fact_fixture_shape() -> None:
    """夹具字段与成员 3 合同一致；kind 三类齐全，occurred_at 带时区且按 UTC 序列化。"""
    assert DAILY_FACTS[DATE_EMPTY] == []
    facts = DAILY_FACTS[DATE_WITH_FACTS]
    assert len(facts) == 3  # 成员 3 已拍板：固定三条，medication/health/follow_up 各一
    kinds: set[str] = set()
    for fact in facts:
        assert set(fact) == FACT_FIELDS
        kinds.add(fact["kind"])
        assert fact["kind"] in FACT_KINDS
        occurred_at = datetime.fromisoformat(fact["occurred_at"].replace("Z", "+00:00"))
        assert occurred_at.utcoffset() is not None  # 必须带时区
        assert occurred_at.astimezone(UTC).isoformat().endswith("+00:00")  # 序列化统一 UTC
    assert kinds == FACT_KINDS


def test_fixture_aligns_with_daily_report_validator() -> None:
    """夹具形状与 DailyReport 校验器一致：有事实→ready 必有摘要+版本；空日→三无。"""
    facts = DAILY_FACTS[DATE_WITH_FACTS]
    ready = DailyReport.model_validate(
        {
            "elder_id": ELDER_ID,
            "business_date": DATE_WITH_FACTS,
            "status": "ready",
            "summary": f"今日有 {len(facts)} 条生活记录。",
            "report_version": 1,
        }
    )
    assert ready.status == "ready" and ready.report_version is not None
    assert ready.audio_url is None  # ready 的音频允许为空

    empty = DailyReport.model_validate(
        {"elder_id": ELDER_ID, "business_date": DATE_EMPTY, "status": "empty"}
    )
    assert (empty.summary, empty.audio_url, empty.report_version) == (None, None, None)


def test_empty_day_fixture_rejects_fake_content() -> None:
    """空日禁止虚假数据：空事实组既不能伪装 ready，也不能带内容。"""
    assert DAILY_FACTS[DATE_EMPTY] == []
    with pytest.raises(ValidationError):
        DailyReport.model_validate(
            {
                "elder_id": ELDER_ID,
                "business_date": DATE_EMPTY,
                "status": "ready",
                "summary": "空日伪造摘要",
            }
        )
    with pytest.raises(ValidationError):
        DailyReport.model_validate(
            {
                "elder_id": ELDER_ID,
                "business_date": DATE_EMPTY,
                "status": "empty",
                "summary": "空日带摘要",
            }
        )


# ---------------------------------------------------------------------------
# Day04 红测：日报三连（ready/empty/脱敏）+ 样例跨文件对账守卫
# ---------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from companion.contracts.ports import AuthContext  # noqa: E402
from companion.services.port import ServicesPort  # noqa: E402

FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures"
FAMILY = AuthContext(
    actor_id="family_demo_01",
    role="family",
    elder_id=ELDER_ID,
    identity_mode="verified",
)


class FakeCareGateway:
    """成员 3 CareGateway.daily_facts 直调合同的 Fake：按夹具吐 DailyFact 列表。"""

    def __init__(self, facts: dict[date, list[dict[str, str]]]) -> None:
        self._facts = facts

    async def daily_facts(self, elder_id: str, business_date: date) -> list[dict[str, str]]:
        return self._facts.get(business_date, [])


def make_port(facts: dict[date, list[dict[str, str]]]) -> ServicesPort:
    """装配 ServicesPort：日报服务注入 DailyFact Fake，不依赖成员 3 实时服务。"""
    from companion.services.report import DailyReportRepo, ReportService
    from companion.services.repos import MediaRepo

    return ServicesPort(
        repo=MediaRepo(),
        reports=ReportService(repo=DailyReportRepo(), care=FakeCareGateway(facts)),
    )


async def test_report_ready_from_facts() -> None:
    """DATE_WITH_FACTS 有 3 条事实 → status=ready、summary 非空、report_version≥1。"""
    from companion.services.api import DailyReport, ReportFilters

    port = make_port(DAILY_FACTS)
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_WITH_FACTS)},
    )
    assert isinstance(report, DailyReport)
    assert report.status == "ready"
    assert report.summary  # 非空
    assert report.report_version is not None and report.report_version >= 1


async def test_report_empty_day() -> None:
    """DATE_EMPTY 无事实 → empty 三无（summary/audio_url/report_version 全 null，E19）。"""
    from companion.services.api import DailyReport, ReportFilters

    port = make_port(DAILY_FACTS)
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_EMPTY)},
    )
    assert isinstance(report, DailyReport)
    assert report.status == "empty"
    assert (report.summary, report.audio_url, report.report_version) == (None, None, None)


async def test_report_summary_is_desensitized() -> None:
    """摘要只取 summary_fragment 与条数：用药明细、健康原始数值、来源与时间戳一律不得出现。"""
    from companion.services.api import DailyReport, ReportFilters

    sensitive_facts = {
        DATE_WITH_FACTS: [
            {
                "source_id": "med_plan_demo_01",
                "kind": "medication",
                "occurred_at": "2026-12-07T00:01:00Z",
                "summary_fragment": "长者自述已服。",
                # 模拟成员 3 原始记录里的敏感明细，绝不允许漏进摘要
                "drug_name": "氨氯地平",
                "dose": "5mg",
                "bp": "165/95",
            }
        ]
    }
    port = make_port(sensitive_facts)
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_WITH_FACTS)},
    )
    assert isinstance(report, DailyReport)
    summary = report.summary
    assert summary is not None
    for leak in ("氨氯地平", "5mg", "165/95", "med_plan_demo_01", "2026-12-07T"):
        assert leak not in summary, f"摘要泄露敏感字段：{leak}"
    assert "长者自述已服。" in summary  # 脱敏片段本身要保留


def test_http_samples_align_with_report_builder() -> None:
    """守则2 样例即测试：http.examples.json 日报样例穿真实现比对，且与 HTTP_SAMPLES 双侧守卫。"""
    import json

    from companion.services.report import build_summary
    from companion.tests.test_services_contract import HTTP_SAMPLES

    samples = json.loads((FIXTURES / "http.examples.json").read_text(encoding="utf-8"))
    # ready 样例：日期与夹具语义一致（12-07 有事实），摘要与真实现产物全等
    ready_sample = samples["family_report_ready"]["response"]
    assert ready_sample["error"] is None
    ready = DailyReport.model_validate(ready_sample["data"])
    assert ready.business_date == DATE_WITH_FACTS and ready.status == "ready"
    assert ready.summary == build_summary(DAILY_FACTS[DATE_WITH_FACTS])
    # empty 样例：日期必须是 DATE_EMPTY（12-01），三无
    empty_sample = samples["family_report_empty"]["response"]
    assert empty_sample["error"] is None
    empty = DailyReport.model_validate(empty_sample["data"])
    assert empty.business_date == DATE_EMPTY
    assert (empty.summary, empty.audio_url, empty.report_version) == (None, None, None)
    # 403 / 无音频 两类与冻结的 HTTP_SAMPLES 逐字一致（任一侧漂移即红）
    for name in ("family_report_forbidden", "family_report_audio_missing"):
        assert samples[name]["response"] == HTTP_SAMPLES[name]["response"], name
