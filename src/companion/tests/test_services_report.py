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
    """两组夹具字段与成员 3 合同一致；kind 落在冻结枚举且三类齐全，occurred_at 带时区并按 UTC 序列化。"""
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
