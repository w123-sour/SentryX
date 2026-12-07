"""TTS mock：返回占位音频字节，供口型同步与测试联调。"""

from __future__ import annotations

import logging

from companion.infra.adapters.base import TtsAdapter

logger = logging.getLogger(__name__)


class MockTtsAdapter(TtsAdapter):
    async def synthesize(self, text: str, *, voice_id: str) -> bytes:
        logger.info("MOCK TTS voice_id=%s text=%s", voice_id, text[:40])
        return f"<mock-audio:{voice_id}:{len(text)}>".encode("utf-8")
