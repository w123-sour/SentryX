"""微信推送 mock：日志打印 + 预设成功结果，保留 sent 列表便于断言。"""

from __future__ import annotations

import logging
from typing import Any

from companion.infra.adapters.base import NotificationAdapter

logger = logging.getLogger(__name__)


class MockNotificationAdapter(NotificationAdapter):
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_report(
        self,
        *,
        elder_id: str,
        openid: str,
        template_id: str,
        data: dict[str, Any],
        channel: str = "official_account",
    ) -> bool:
        logger.info(
            "MOCK 微信推送 channel=%s elder_id=%s openid=%s template=%s",
            channel,
            elder_id,
            openid,
            template_id,
        )
        self.sent.append(
            {
                "channel": channel,
                "elder_id": elder_id,
                "openid": openid,
                "template_id": template_id,
                "data": data,
            }
        )
        return True  # 预设成功，业务方无感知
