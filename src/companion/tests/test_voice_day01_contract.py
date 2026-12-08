"""成员 4 Day01 语音样例契约测试。

目的：让 contracts/fixtures 下的语音样例始终能被冻结模型解析，
防止文档已改成 speech.transcript.v1、样例却还停留在 asr.* 草案名。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from companion.contracts.events import (
    CallRequested,
    SpeechCancel,
    SpeechPlayback,
    SpeechTranscript,
)

# src/companion/tests/ 向上四级即仓库根，fixtures 固定放在 contracts/fixtures。
FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures"


def load_event(name: str) -> dict[str, Any]:
    """读取一份事件样例；样例必须是 UTF-8，避免 Windows 默认编码误读中文。"""
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("fixture", "model"),
    [
        ("call.requested.v1.json", CallRequested),
        ("speech.transcript.partial.v1.json", SpeechTranscript),
        ("speech.transcript.final.v1.json", SpeechTranscript),
        ("speech.cancel.v1.json", SpeechCancel),
        ("speech.playback.v1.json", SpeechPlayback),
    ],
)
def test_voice_event_fixture_matches_frozen_schema(fixture: str, model: Any) -> None:
    """样例必须能被对应事件模型解析，且 event_type 与样例声明一致。"""
    raw = load_event(fixture)
    event = model.model_validate(raw)
    assert event.version == 1
    assert event.event_type == raw["event_type"]


def test_transcript_rejects_extra_elapsed_ms() -> None:
    """elapsed_ms 不在冻结字段表中，必须被拒绝，防止有人私加字段绕过契约。"""
    raw = load_event("speech.transcript.final.v1.json")
    raw["payload"]["elapsed_ms"] = 320
    with pytest.raises(ValidationError):
        SpeechTranscript.model_validate(raw)


def test_turn_id_rejects_colon() -> None:
    """turn_id 只允许 [A-Za-z0-9_-]，冒号会破坏 "{session_id}-{seq}" 约定。"""
    raw = load_event("speech.transcript.final.v1.json")
    raw["payload"]["turn_id"] = "sess_0001:3"
    with pytest.raises(ValidationError):
        SpeechTranscript.model_validate(raw)
