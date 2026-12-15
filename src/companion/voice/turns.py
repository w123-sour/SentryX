"""E10-D 来源核验登记簿（语音侧）。

成员3 裁决要求：核验至少支持设备归属、语音会话、turn_id、是否已定稿、
是否已取消，并保留合理的重试核验窗口。本登记簿只记 device/session/turn
状态与时间戳，**不持有 elder_id、不做长者身份授权**（授权仍走四层身份锚点
与 runtime 注入）。成员1 统一协调可信来源核验接口，成员2（DialogueIn）与
成员3（HealthIn）分别接入；客户端伪造的 source_event_id 在此核验失败。

登记簿是进程内只读事实源：签发/定稿/取消由 SpeechRuntime 在契约事件路径上
登记，消费方只读核验。重启即清空——重试窗口内的跨重启核验不承诺（消费方
按未确认来源降级，不得写个人数据）。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

# 重试核验窗口：覆盖 care/dialogue 的重试与幂等重放（分钟级），过期按未知降级
DEFAULT_TURN_VERIFY_WINDOW_S = 600.0


@dataclass
class TurnRecord:
    """一条已签发 turn 的核验事实；时间戳用单调时钟，免系统改时间干扰。"""

    turn_id: str
    session_id: str
    device_id: str
    issued_at: float
    finalized_at: float | None = None
    cancelled: bool = False


@dataclass(frozen=True)
class TurnVerification:
    """核验结果六要素：已知/设备归属/会话归属/已定稿/已取消/窗口内。"""

    known: bool
    device_match: bool
    session_match: bool
    finalized: bool
    cancelled: bool
    within_window: bool

    @property
    def writable(self) -> bool:
        """消费方写闸参考：仅归属匹配、已定稿、未取消、窗口内的 turn 可触发个人写入。"""
        return (
            self.known
            and self.device_match
            and self.session_match
            and self.finalized
            and not self.cancelled
            and self.within_window
        )


class TurnVerifier(Protocol):
    """成员1 统一可信来源核验接口对接本协议；语音侧提供实现。"""

    def verify(
        self, device_id: str, turn_id: str, session_id: str | None = None
    ) -> TurnVerification: ...


class TurnRegistry:
    """按 (device_id, session_id) 分桶的 turn 登记簿；过期记录惰性清理。"""

    def __init__(
        self,
        window_s: float = DEFAULT_TURN_VERIFY_WINDOW_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._window_s = window_s
        self._clock = clock
        self._turns: dict[tuple[str, str], dict[str, TurnRecord]] = {}

    def open(self, device_id: str, session_id: str, turn_id: str) -> None:
        bucket = self._turns.setdefault((device_id, session_id), {})
        self._prune(bucket)
        bucket.setdefault(
            turn_id,
            TurnRecord(
                turn_id=turn_id,
                session_id=session_id,
                device_id=device_id,
                issued_at=self._clock(),
            ),
        )

    def finalize(self, device_id: str, session_id: str, turn_id: str) -> None:
        record = self._turns.get((device_id, session_id), {}).get(turn_id)
        if record is not None and record.finalized_at is None:
            record.finalized_at = self._clock()

    def cancel(self, device_id: str, session_id: str, turn_id: str) -> None:
        # 取消可能先于 partial 到达（平板打断快于 ASR 首帧）：登记墓碑，晚到帧仍被弃
        bucket = self._turns.setdefault((device_id, session_id), {})
        record = bucket.get(turn_id)
        if record is None:
            record = TurnRecord(
                turn_id=turn_id,
                session_id=session_id,
                device_id=device_id,
                issued_at=self._clock(),
            )
            bucket[turn_id] = record
        record.cancelled = True

    def verify(
        self, device_id: str, turn_id: str, session_id: str | None = None
    ) -> TurnVerification:
        now = self._clock()
        record: TurnRecord | None = None
        for (dev, _sess), bucket in self._turns.items():
            if dev != device_id:
                continue
            candidate = bucket.get(turn_id)
            if candidate is not None:
                record = candidate
                break
        if record is None:
            return TurnVerification(False, False, False, False, False, False)
        anchor = record.finalized_at if record.finalized_at is not None else record.issued_at
        within = (now - anchor) <= self._window_s
        if not within:
            self._turns.get((device_id, record.session_id), {}).pop(turn_id, None)
        return TurnVerification(
            known=True,
            device_match=True,
            session_match=session_id is None or session_id == record.session_id,
            finalized=record.finalized_at is not None,
            cancelled=record.cancelled,
            within_window=within,
        )

    def _prune(self, bucket: dict[str, TurnRecord]) -> None:
        now = self._clock()
        expired = [
            tid
            for tid, rec in bucket.items()
            if (now - (rec.finalized_at if rec.finalized_at is not None else rec.issued_at))
            > self._window_s
        ]
        for tid in expired:
            del bucket[tid]
