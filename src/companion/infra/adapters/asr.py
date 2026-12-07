"""ASR mock：返回预设转写文本，供对话流与测试联调。"""

from __future__ import annotations

import logging

from companion.infra.adapters.base import AsrAdapter

logger = logging.getLogger(__name__)


class MockAsrAdapter(AsrAdapter):
    def __init__(self, preset_text: str = "我想听越剧") -> None:
        self._preset_text = preset_text

    async def transcribe(self, audio: bytes, *, elder_id: str) -> str:
        logger.info("MOCK ASR elder_id=%s audio_bytes=%d", elder_id, len(audio))
        return self._preset_text
