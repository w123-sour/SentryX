"""外部依赖抽象接口：业务代码只依赖这些接口，真实实现可在配置层切换。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class NotificationAdapter(ABC):
    """微信推送（公众号模板消息）。channel 字段预留多渠道切换。"""

    @abstractmethod
    def send_report(
        self,
        *,
        elder_id: str,
        openid: str,
        template_id: str,
        data: dict[str, Any],
        channel: str = "official_account",
    ) -> bool:
        """发送日报，返回是否成功。"""


class AsrAdapter(ABC):
    """流式语音识别。"""

    @abstractmethod
    async def transcribe(self, audio: bytes, *, elder_id: str) -> str: ...


class TtsAdapter(ABC):
    """流式语音合成。"""

    @abstractmethod
    async def synthesize(self, text: str, *, voice_id: str) -> bytes: ...


class HisAdapter(ABC):
    """医院 HIS / 护工工单系统对接。"""

    @abstractmethod
    def create_work_order(self, *, elder_id: str, order_type: str, detail: str) -> str:
        """返回工单号。"""


class MediaAdapter(ABC):
    """戏曲/影视片库检索。"""

    @abstractmethod
    def search(
        self,
        *,
        media_type: str,
        genre: str | None = None,
        era: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]: ...
