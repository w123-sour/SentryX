"""适配器工厂：配置切换 mock / real，业务代码不感知。"""

from __future__ import annotations

from companion.config import Settings
from companion.infra.adapters.asr import MockAsrAdapter
from companion.infra.adapters.base import (
    AsrAdapter,
    EmbeddingAdapter,
    HisAdapter,
    MediaAdapter,
    NotificationAdapter,
    TtsAdapter,
)
from companion.infra.adapters.embedding import (
    MockEmbeddingAdapter,
    OpenAICompatibleEmbeddingAdapter,
)
from companion.infra.adapters.his import MockHisAdapter
from companion.infra.adapters.media import MockMediaAdapter
from companion.infra.adapters.notification import MockNotificationAdapter
from companion.infra.adapters.tts import EdgeTtsAdapter, MockTtsAdapter


def _not_implemented(name: str) -> NotImplementedError:
    return NotImplementedError(
        f"真实 {name} 适配器待接入：实现 {name} 抽象接口并在工厂中注册即可，业务代码无需改动"
    )


def get_notification_adapter(settings: Settings) -> NotificationAdapter:
    if settings.notification_adapter == "mock":
        return MockNotificationAdapter()
    raise _not_implemented("NotificationAdapter")


def get_asr_adapter(settings: Settings) -> AsrAdapter:
    if settings.asr_adapter == "mock":
        return MockAsrAdapter()
    raise _not_implemented("AsrAdapter")


def get_tts_adapter(settings: Settings) -> TtsAdapter:
    if settings.tts_adapter == "mock":
        return MockTtsAdapter()
    return EdgeTtsAdapter()


def get_his_adapter(settings: Settings) -> HisAdapter:
    if settings.his_adapter == "mock":
        return MockHisAdapter()
    raise _not_implemented("HisAdapter")


def get_media_adapter(settings: Settings) -> MediaAdapter:
    if settings.media_adapter == "mock":
        return MockMediaAdapter()
    raise _not_implemented("MediaAdapter")


def get_embedding_adapter(settings: Settings) -> EmbeddingAdapter:
    if settings.embedding_adapter == "mock":
        return MockEmbeddingAdapter()
    return OpenAICompatibleEmbeddingAdapter(
        base_url=settings.embedding_base_url,
        api_key=settings.embedding_api_key,
        model=settings.embedding_model,
        timeout_ms=settings.embedding_timeout_ms,
        dimensions=settings.embedding_dimension,
    )


__all__ = [
    "AsrAdapter",
    "EmbeddingAdapter",
    "HisAdapter",
    "MediaAdapter",
    "NotificationAdapter",
    "TtsAdapter",
    "get_asr_adapter",
    "get_embedding_adapter",
    "get_his_adapter",
    "get_media_adapter",
    "get_notification_adapter",
    "get_tts_adapter",
]
