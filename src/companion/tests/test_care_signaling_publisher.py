"""care 外呼事件发布到语音链路的适配层。"""

from datetime import UTC, datetime, timedelta

import pytest

from companion.care.signaling_publisher import (
    DeviceOffline,
    OfflineCallPublisher,
    SignalingCallPublisher,
)
from companion.contracts.events import CallRequested, CallRequestedPayload

NOW = datetime(2026, 12, 11, 12, 0, tzinfo=UTC)


def _event() -> CallRequested:
    return CallRequested(
        event_id="evt_001",
        occurred_at=NOW,
        trace_id="trace_001",
        payload=CallRequestedPayload(
            call_id="call_001",
            device_id="pad_demo_01",
            purpose="medication",
            reference_id="rem_001",
            expires_at=NOW + timedelta(minutes=5),
        ),
    )


async def test_publish_forwards_contract_event_to_device() -> None:
    """推送体必须是契约事件原文：平板按 event_type + payload.call_id 识别来电。"""
    sent: list[tuple[str, dict[str, object]]] = []

    async def push(device_id: str, event: dict[str, object]) -> bool:
        sent.append((device_id, event))
        return True

    await SignalingCallPublisher(push).publish(_event())

    ((device_id, event),) = sent
    assert device_id == "pad_demo_01"
    assert event["event_type"] == "call.requested.v1"
    payload = event["payload"]
    assert isinstance(payload, dict)
    assert payload["call_id"] == "call_001"
    assert payload["reference_id"] == "rem_001"
    # 过期时间要能过 JSON：序列化成 ISO 字符串，不是 datetime 对象
    assert isinstance(payload["expires_at"], str)


async def test_publish_raises_when_device_offline() -> None:
    """离线必须抛：留着 outbox 的 pending 行让下一轮重发，不能静默算成功。"""

    async def push(device_id: str, event: dict[str, object]) -> bool:
        return False

    with pytest.raises(DeviceOffline):
        await SignalingCallPublisher(push).publish(_event())


async def test_offline_stub_always_raises() -> None:
    """语音链路关闭时同样按不可达处理，提醒走到底仍然转单。"""
    with pytest.raises(DeviceOffline):
        await OfflineCallPublisher().publish(_event())
