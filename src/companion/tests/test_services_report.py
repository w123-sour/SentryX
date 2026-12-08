"""Day01 日报事实夹具：成员 3 合同字段的两组样本，与 DailyReport 校验器自洽。"""

from datetime import date

import pytest
from pydantic import ValidationError

from companion.services.api import DailyReport

# 沿用 contracts/fixtures/http.examples.json 已有值
ELDER_ID = "elder_demo_a"
DATE_WITH_FACTS = date(2026, 12, 7)  # "2026-12-07"：有事实 → 对应 ready
DATE_EMPTY = date(2026, 12, 1)  # "2026-12-01"：事实为空 → 对应 empty

# 成员 3 的 DailyFact 合同字段（不读他的 ORM/数据库，只按合同字段构造）
FACT_FIELDS = {"source_id", "kind", "occurred_at", "summary_fragment"}
DAILY_FACTS: dict[date, list[dict[str, str]]] = {
    DATE_WITH_FACTS: [
        {
            "source_id": "fact_demo_meal",
            "kind": "meal",
            "occurred_at": "2026-12-07T08:15:00+08:00",
            "summary_fragment": "早餐进食正常",
        },
        {
            "source_id": "fact_demo_med",
            "kind": "medication",
            "occurred_at": "2026-12-07T09:00:00+08:00",
            "summary_fragment": "按时服药",
        },
        {
            "source_id": "fact_demo_walk",
            "kind": "activity",
            "occurred_at": "2026-12-07T15:30:00+08:00",
            "summary_fragment": "午后散步半小时",
        },
    ],
    DATE_EMPTY: [],
}


def test_daily_fact_fixture_shape() -> None:
    """两组夹具字段与成员 3 合同一致；有事实组 2–3 条，空日组为空。"""
    assert DAILY_FACTS[DATE_EMPTY] == []
    facts = DAILY_FACTS[DATE_WITH_FACTS]
    assert 2 <= len(facts) <= 3
    for fact in facts:
        assert set(fact) == FACT_FIELDS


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
