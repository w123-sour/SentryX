"""mock adapter 与 System One 分类器测试。"""

from __future__ import annotations

from httpx import AsyncClient

from companion.infra.adapters.his import MockHisAdapter
from companion.infra.adapters.media import MockMediaAdapter
from companion.infra.adapters.notification import MockNotificationAdapter
from companion.system_one.base import Intent
from companion.system_one.mock import MockClassifier
from companion.tests.conftest import device_token


def test_mock_notification_records_send() -> None:
    adapter = MockNotificationAdapter()
    assert (
        adapter.send_report(
            elder_id="elder-1",
            openid="openid-1",
            template_id="tpl-1",
            data={"today": "挺好的"},
        )
        is True
    )
    assert adapter.sent[0]["channel"] == "official_account"


def test_mock_his_returns_incrementing_order_id() -> None:
    adapter = MockHisAdapter()
    first = adapter.create_work_order(elder_id="elder-1", order_type="missed", detail="未确认")
    second = adapter.create_work_order(elder_id="elder-1", order_type="missed", detail="未确认")
    assert first != second
    assert len(adapter.orders) == 2


def test_mock_media_filters_by_type() -> None:
    adapter = MockMediaAdapter()
    rows = adapter.search(media_type="opera", genre="越剧", limit=3)
    assert len(rows) == 3
    assert all(row["type"] == "opera" for row in rows)


def test_mock_classifier_routes_simple_intent() -> None:
    decision = MockClassifier().classify("我想听越剧")
    assert decision.intent is Intent.OPERA
    assert decision.confidence >= 0.85
    assert decision.needs_escalation is False


def test_mock_classifier_escalates_unknown() -> None:
    decision = MockClassifier().classify("今天随便说点什么")
    assert decision.intent is Intent.OTHER
    assert decision.needs_escalation is True


def test_mock_classifier_sensitive_short_circuits() -> None:
    decision = MockClassifier().classify("我刚才跌倒了")
    assert decision.is_sensitive is True
    assert decision.needs_escalation is False


async def test_sensitive_dialogue_creates_work_order(client: AsyncClient) -> None:
    resp = await client.post(
        "/api/v1/dialogues",
        json={"text": "我跌倒了"},
        headers={"Authorization": f"Bearer {device_token()}"},
    )
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["is_sensitive"] is True
    assert data["work_order_id"] is not None
