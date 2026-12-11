"""U5 来电回执闭环：call.response.v1 → care 域 delivery 落库。

真库里 consume_call_delivery 的读写语义已由 test_care_day05_postgres 覆盖，
这里只钉四件生产装配上的事：
1. 回执字段原样搬到 delivery 口径（call_id/event_id/occurred_at 不能丢）；
2. _on_call_response 真的把回执交给了 care 仓储（不是收下就扔）；
3. 畸形事件不炸进程（设备侧脏数据不能让 WS 循环挂掉）；
4. 落库日志带 trace_id（平板回填后与调度侧同一条，否则 grep 不出一条链路）。
"""

import logging
from datetime import UTC, datetime

import pytest

from companion import main as main_module
from companion.care.call_delivery import DeliveryReceipt
from companion.contracts.events import CallResponse
from companion.main import _delivery_from_response, _on_call_response

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def _response(status: str) -> CallResponse:
    return CallResponse.model_validate(
        {
            "event_id": f"evt_{status}",
            "event_type": "call.response.v1",
            "occurred_at": NOW.isoformat(),
            "trace_id": "trace_001",
            "payload": {"call_id": "call_001", "status": status},
        }
    )


class _FakeAttempt:
    """冒充真库 lock_attempt 拿到的事务对象：只记 save 了什么。"""

    def __init__(self) -> None:
        self.saved: list[DeliveryReceipt] = []

    async def __aenter__(self) -> "_FakeAttempt":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False

    async def get_delivery(self) -> DeliveryReceipt | None:
        return None

    async def save_delivery(self, receipt: DeliveryReceipt) -> None:
        self.saved.append(receipt)


class _FakeRepository:
    def __init__(self) -> None:
        self.attempt = _FakeAttempt()
        self.locked: list[str] = []

    def lock_attempt(self, call_id: str) -> _FakeAttempt:
        self.locked.append(call_id)
        return self.attempt


async def test_response_maps_to_delivery_keeping_identity() -> None:
    """三个标识必须原样带过去：care 靠 call_id 找行，靠 event_id/时间判重放与晚到。"""
    delivery = _delivery_from_response(_response("accepted"))
    assert delivery.event_type == "call.delivery.v1"
    assert delivery.event_id == "evt_accepted"
    assert delivery.trace_id == "trace_001"
    assert delivery.occurred_at == NOW
    assert delivery.payload.call_id == "call_001"
    assert delivery.payload.status == "accepted"


async def test_declined_is_not_treated_as_accepted() -> None:
    """拒接不能被当成接听：状态原样透传，否则 care 会把拒服当已确认。"""
    assert _delivery_from_response(_response("declined")).payload.status == "declined"


async def test_on_call_response_hands_receipt_to_care_repo(monkeypatch: pytest.MonkeyPatch) -> None:
    """钩子要真的落库，不是解析完就丢。"""
    fake = _FakeRepository()
    monkeypatch.setattr(main_module, "PostgresReminderRepository", lambda sessions: fake)
    monkeypatch.setattr(main_module.app.state, "session_factory", object(), raising=False)

    await _on_call_response(
        {
            "event_id": "evt_accepted",
            "event_type": "call.response.v1",
            "occurred_at": NOW.isoformat(),
            "trace_id": "trace_001",
            "payload": {"call_id": "call_001", "status": "accepted"},
        }
    )

    assert fake.locked == ["call_001"]
    (receipt,) = fake.attempt.saved
    assert receipt.event_id == "evt_accepted"
    assert receipt.status == "accepted"


async def test_malformed_response_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    """设备侧脏事件只记 debug：不能把 WS 事件循环炸掉，也不能误写库。"""
    fake = _FakeRepository()
    monkeypatch.setattr(main_module, "PostgresReminderRepository", lambda sessions: fake)

    await _on_call_response({"event_type": "call.response.v1", "payload": {}})

    assert fake.locked == []


async def test_receipt_log_carries_trace_id(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """落库日志必须带 trace_id：平板已回填同一条 trace，不打出来就 grep 不到链路。"""
    fake = _FakeRepository()
    monkeypatch.setattr(main_module, "PostgresReminderRepository", lambda sessions: fake)
    monkeypatch.setattr(main_module.app.state, "session_factory", object(), raising=False)

    with caplog.at_level(logging.INFO, logger="companion.main"):
        await _on_call_response(
            {
                "event_id": "evt_accepted",
                "event_type": "call.response.v1",
                "occurred_at": NOW.isoformat(),
                "trace_id": "trace_001",
                "payload": {"call_id": "call_001", "status": "accepted"},
            }
        )

    assert "trace_001" in caplog.text
    assert "updated" in caplog.text
