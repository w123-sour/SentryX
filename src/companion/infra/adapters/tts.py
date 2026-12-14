"""TTS 适配器：mock 占位字节（测试/演示）+ Edge-TTS 云端合成（real 档位）。

进程内不起任何语音模型（硬规则1）；real 档位经 edge-tts 调云端 TTS 返回 mp3
字节；云端失败/超时/空音频抛 TtsError，由消费方（日报 _synthesize）降级纯文字。
edge-tts 在 optional extra tts、CI 不装——懒导入，缺依赖 real 档构造即拒。
"""

from __future__ import annotations

import asyncio
import importlib.util
import logging
from collections.abc import Awaitable, Callable

from companion.infra.adapters.base import TtsAdapter

logger = logging.getLogger(__name__)

# 测试注入缝：(text, voice_id) -> 音频字节；缺省走 edge-tts 云端
Synthesizer = Callable[[str, str], Awaitable[bytes]]


class TtsError(Exception):
    """TTS 云端调用失败/超时/空音频；不吞错、不假造音频字节。"""


class MockTtsAdapter(TtsAdapter):
    async def synthesize(self, text: str, *, voice_id: str) -> bytes:
        logger.info("MOCK TTS voice_id=%s text=%s", voice_id, text[:40])
        return f"<mock-audio:{voice_id}:{len(text)}>".encode()


async def _edge_tts_synthesize(text: str, voice_id: str) -> bytes:
    """Edge-TTS 云端合成（懒导入：edge-tts 不进主依赖，CI 只装 --extra dev）。"""
    import edge_tts

    chunks: list[bytes] = []
    async for chunk in edge_tts.Communicate(text, voice_id).stream():
        if chunk.get("type") == "audio" and isinstance(chunk.get("data"), (bytes, bytearray)):
            chunks.append(bytes(chunk["data"]))
    return b"".join(chunks)


class EdgeTtsAdapter(TtsAdapter):
    """Edge-TTS 云端合成（real 档位）：synthesize 返回 mp3 音频字节。

    `synthesizer` 可注入供测试（缺省走 edge-tts 云端）；缺 edge-tts 依赖时
    构造即拒（fail-closed，防 S2 式静默失效）；超时/失败/空音频抛 TtsError。
    """

    def __init__(
        self,
        *,
        timeout_ms: int = 30000,
        synthesizer: Synthesizer | None = None,
    ) -> None:
        if timeout_ms <= 0:
            raise ValueError("timeout_ms 必须大于 0")
        if synthesizer is None and importlib.util.find_spec("edge_tts") is None:
            raise ValueError("TTS real 档位需要安装 edge-tts（uv sync --extra tts）")
        self._timeout_seconds = timeout_ms / 1000
        self._synthesize: Synthesizer = synthesizer or _edge_tts_synthesize

    async def synthesize(self, text: str, *, voice_id: str) -> bytes:
        try:
            audio = await asyncio.wait_for(self._synthesize(text, voice_id), self._timeout_seconds)
        except TimeoutError as exc:
            raise TtsError(f"TTS 合成超时（>{self._timeout_seconds:.0f}s）") from exc
        except Exception as exc:
            raise TtsError(f"TTS 云端调用失败：{exc}") from exc
        if not audio:
            raise TtsError("TTS 返回音频为空")
        return audio
