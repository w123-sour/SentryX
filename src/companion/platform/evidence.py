"""语音证据 JSONL：给 M-02 复算转写/播放，不进业务库。

硬约束（U4 定稿）：只留 device_id / turn_id / trace_id 这类定位字段，
不得写入 elder_id、姓名、房间号或任何原文/音频——原文长度也只记字符数。
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

LOG = logging.getLogger(__name__)

# 白名单而非黑名单：新增字段默认不落盘，避免哪天上游多塞一个 elder_id 就漏进证据
_EVIDENCE_FIELDS = frozenset(
    {
        "event_id",
        "event_type",
        "version",
        "occurred_at",
        "trace_id",
        "device_id",
        "turn_id",
        "session_id",
        "is_final",
        "completed",
        "reason",
        "text_chars",
    }
)

# G5：契约信封把定位/计时字段放在 payload 里（speech.transcript.v1 / speech.playback.v1），
# 只抽顶层会丢掉 turn_id/played_ms，M-02 时延无法复算。这里把 payload 中的白名单字段
# 提升到顶层再落盘；原文与身份字段一律不提升（text 只收敛成长度）。
_PAYLOAD_FIELDS = frozenset(
    {
        "turn_id",
        "session_id",
        "kind",
        "played_ms",
        "completed",
        "audio_ref",
        "started_at",
    }
)


def sanitize_event(event: dict[str, Any]) -> dict[str, Any]:
    """抽白名单字段（含 payload 展平），并把原文收敛成长度。"""
    kept = {key: value for key, value in event.items() if key in _EVIDENCE_FIELDS}
    payload = event.get("payload")
    text: Any = None
    if isinstance(payload, dict):
        for key in _PAYLOAD_FIELDS:
            if key in payload and key not in kept:
                kept[key] = payload[key]
        text = payload.get("text")
    if not isinstance(text, str):
        text = event.get("text")
    if isinstance(text, str):
        kept["text_chars"] = len(text)
    return kept


def _append(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(record, ensure_ascii=False) + "\n")


class SpeechEvidenceWriter:
    """按事件类型分文件的证据落盘；目录为空时整体关闭（不写任何东西）。"""

    def __init__(self, directory: str | Path) -> None:
        self._directory = Path(directory) if str(directory).strip() else None

    @property
    def enabled(self) -> bool:
        return self._directory is not None

    async def write(self, event: dict[str, Any]) -> None:
        if self._directory is None:
            return
        event_type = str(event.get("event_type", "unknown"))
        name = "playback.jsonl" if event_type == "speech.playback.v1" else "transcript.jsonl"
        try:
            # 落盘是旁路：写失败只告警，绝不打断语音链路
            await asyncio.to_thread(_append, self._directory / name, sanitize_event(event))
        except OSError:
            LOG.warning("证据写入失败 type=%s", event_type, exc_info=True)
