"""把预留的提醒外呼事件推到语音链路（平板 WS）。

只做一件事：调 push 推送，推不出去就让异常冒上去。
为什么必须抛：care_call_outbox 的 pending 行是与事件同事务落库的，
抛异常后下一轮 dispatch_reminder 会取回原事件重发；静默成功会让
mark_published 落不下去，调度侧再也分不清"没发"和"发过了"。
"""

from collections.abc import Awaitable, Callable
from typing import Any

from companion.contracts.events import CallRequested


class DeviceOffline(RuntimeError):
    """推送失败：设备离线或 WS 不可达。"""


class SignalingCallPublisher:
    def __init__(self, push: Callable[[str, dict[str, Any]], Awaitable[bool]]) -> None:
        self._push = push

    async def publish(self, event: CallRequested) -> None:
        ok = await self._push(event.payload.device_id, event.model_dump(mode="json"))
        if not ok:
            raise DeviceOffline(event.payload.device_id)


class OfflineCallPublisher:
    """语音链路显式关闭（SPEECH_INTERNAL_TOKEN 未配）时的桩。

    语义等同"设备不可达"：提醒发不出去这件事必须走到期转单，不能静默。
    """

    async def publish(self, event: CallRequested) -> None:
        raise DeviceOffline(event.payload.device_id)
