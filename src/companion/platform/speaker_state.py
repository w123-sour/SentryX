"""声纹会话态：候选 token 本 + 待提升判定（只存内存）。

边界（U4 七项定稿）：
- token 只由 companion 生成，token → elder_id 只在本进程内存，换绑/撤销/超时即丢弃；
- 语音侧只拿 token 与 voiceprint_ref，永不接触 elder_id；
- 待提升结论一次性使用，且必须绑定版本一致才生效，避免换绑后旧判定复活。
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from companion.voice.speaker import MAX_CANDIDATES, CandidateRegistry

# 会话级 TTL：一次会话里候选稳定复用，超时视为新会话重新下发
SESSION_TTL_S = 300.0


@dataclass(frozen=True)
class PendingPromotion:
    """一次待提升结论：只在下一次已鉴权请求里消费一次。"""

    elder_id: str
    mode: str
    confidence: float
    binding_version: int | None
    created_at: float


class PendingPromotionStore:
    """device_id → 待提升结论；take() 取出即删，天然一次性。"""

    def __init__(self, ttl_s: float = SESSION_TTL_S) -> None:
        self._ttl = ttl_s
        self._items: dict[str, PendingPromotion] = {}

    def put(
        self,
        device_id: str,
        *,
        elder_id: str,
        mode: str,
        confidence: float,
        binding_version: int | None,
    ) -> None:
        self._items[device_id] = PendingPromotion(
            elder_id=elder_id,
            mode=mode,
            confidence=confidence,
            binding_version=binding_version,
            created_at=time.monotonic(),
        )

    def take(self, device_id: str, binding_version: int | None) -> PendingPromotion | None:
        """取走结论：绑定版本不一致或已超时都返回 None，不留后门。"""
        item = self._items.pop(device_id, None)
        if item is None:
            return None
        if item.binding_version != binding_version:
            return None
        if time.monotonic() - item.created_at > self._ttl:
            return None
        return item

    def clear(self, device_id: str) -> None:
        self._items.pop(device_id, None)

    def clear_all(self) -> None:
        self._items.clear()


@dataclass
class _Bucket:
    registry: CandidateRegistry = field(default_factory=CandidateRegistry)
    binding_version: int | None = None
    created_at: float = field(default_factory=time.monotonic)

    def expired(self, ttl_s: float) -> bool:
        return time.monotonic() - self.created_at > ttl_s


class CandidateBook:
    """按设备分桶的候选 token 本；同设备同绑定版本内 token 稳定。"""

    def __init__(self, ttl_s: float = SESSION_TTL_S, limit: int = MAX_CANDIDATES) -> None:
        self._ttl = ttl_s
        self._limit = limit
        self._buckets: dict[str, _Bucket] = {}

    def issue(
        self, device_id: str, binding_version: int | None, elder_ids: list[str]
    ) -> dict[str, str]:
        """返回 token → elder_id；顺序与 elder_ids 一致，最多 limit 个。"""
        bucket = self._buckets.get(device_id)
        if bucket is None or bucket.binding_version != binding_version or bucket.expired(self._ttl):
            # 换绑或超时：整桶作废，旧 token 立刻不可解析
            bucket = _Bucket(binding_version=binding_version)
            self._buckets[device_id] = bucket
        for elder_id in elder_ids[: self._limit]:
            bucket.registry.issue(elder_id)
        return bucket.registry.mapping()

    def mapping(self, device_id: str) -> dict[str, str]:
        bucket = self._buckets.get(device_id)
        if bucket is None or bucket.expired(self._ttl):
            return {}
        return bucket.registry.mapping()

    def clear(self, device_id: str) -> None:
        self._buckets.pop(device_id, None)

    def clear_all(self) -> None:
        self._buckets.clear()
