"""G5 证据展平 + M-02 时延报告单测（合成信封，不依赖真实语音链路）。"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

from companion.platform.evidence import sanitize_event

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "voice_latency_report.py"


def _load() -> ModuleType:
    existing = sys.modules.get("voice_latency_report")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("voice_latency_report", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["voice_latency_report"] = module
    spec.loader.exec_module(module)
    return module


def _transcript_event(**payload_overrides: object) -> dict:
    payload = {
        "turn_id": "sess-1",
        "kind": "final",
        "text": "我吃过药了",
        "confidence": 0.9,
        # 故意塞入身份字段，断言绝不落盘
        "elder_id": "elder-secret",
        "name": "王奶奶",
        "room_id": "room-301",
    }
    payload.update(payload_overrides)
    return {
        "event_id": "evt-1",
        "event_type": "speech.transcript.v1",
        "version": 1,
        "occurred_at": "2026-12-13T10:00:00+00:00",
        "trace_id": "trace-1",
        "elder_id": "elder-secret-top",
        "payload": payload,
    }


def _playback_event(**payload_overrides: object) -> dict:
    payload = {
        "turn_id": "sess-1",
        "session_id": "sess",
        "audio_ref": "tts://chunk-1",
        "started_at": "2026-12-13T10:00:01.200000+00:00",
        "played_ms": 2400,
        "completed": True,
    }
    payload.update(payload_overrides)
    return {
        "event_id": "evt-2",
        "event_type": "speech.playback.v1",
        "version": 1,
        "occurred_at": "2026-12-13T10:00:03.600000+00:00",
        "trace_id": "trace-1",
        "payload": payload,
    }


def test_flatten_transcript_keeps_locator_and_drops_identity() -> None:
    kept = sanitize_event(_transcript_event())
    assert kept["turn_id"] == "sess-1"
    assert kept["kind"] == "final"
    assert kept["text_chars"] == len("我吃过药了")
    for banned in ("text", "elder_id", "name", "room_id", "confidence", "payload"):
        assert banned not in kept


def test_flatten_playback_keeps_timing_fields() -> None:
    kept = sanitize_event(_playback_event())
    assert kept["turn_id"] == "sess-1"
    assert kept["session_id"] == "sess"
    assert kept["played_ms"] == 2400
    assert kept["completed"] is True
    assert kept["audio_ref"] == "tts://chunk-1"
    assert kept["started_at"] == "2026-12-13T10:00:01.200000+00:00"
    assert "payload" not in kept


def test_flat_legacy_event_still_works() -> None:
    kept = sanitize_event(
        {
            "event_type": "speech.transcript.v1",
            "turn_id": "t-old",
            "text": "旧格式",
            "is_final": True,
        }
    )
    assert kept["turn_id"] == "t-old"
    assert kept["text_chars"] == 3
    assert kept["is_final"] is True
    assert "text" not in kept


def test_top_level_takes_precedence_over_payload() -> None:
    event = _transcript_event()
    event["turn_id"] = "top-wins"
    kept = sanitize_event(event)
    assert kept["turn_id"] == "top-wins"


def test_parse_ts_handles_z_and_offset_and_rejects_bad() -> None:
    mod = _load()
    assert mod.parse_ts("2026-12-13T10:00:00Z") is not None
    assert mod.parse_ts("2026-12-13T18:00:00+08:00") is not None
    assert mod.parse_ts("2026-12-13T10:00:00") is None  # naive 拒收
    assert mod.parse_ts("not-a-date") is None
    assert mod.parse_ts(None) is None


def test_percentile_linear_interpolation() -> None:
    mod = _load()
    assert mod.percentile([], 0.5) is None
    assert mod.percentile([7.0], 0.95) == 7.0
    assert mod.percentile([0.0, 10.0], 0.5) == 5.0
    assert mod.percentile([0.0, 10.0], 0.95) == 9.5


def test_pair_turns_final_only_and_first_playback() -> None:
    mod = _load()
    transcripts = [
        {"turn_id": "t1", "kind": "partial", "occurred_at": "2026-12-13T10:00:00Z"},
        {"turn_id": "t1", "kind": "final", "occurred_at": "2026-12-13T10:00:00.500000Z"},
        {"turn_id": "t2", "kind": "final", "occurred_at": "2026-12-13T10:00:02Z"},
    ]
    playbacks = [
        {
            "turn_id": "t1",
            "started_at": "2026-12-13T10:00:01.500000Z",
            "played_ms": 1000,
        },
        {
            "turn_id": "t1",
            "started_at": "2026-12-13T10:00:09Z",
            "played_ms": 9999,
        },
        {"turn_id": "t3", "started_at": "2026-12-13T10:00:05Z", "played_ms": 500},
    ]
    paired = mod.pair_turns(transcripts, playbacks)
    assert paired["latencies_ms"] == [1000.0]  # t1 首条回执，1.5s-0.5s
    assert paired["played_ms"] == [1000.0]
    assert paired["unpaired_finals"] == 1  # t2 无播放
    assert paired["unpaired_playbacks"] == 1  # t3 无 final


def test_summarize_and_report_render() -> None:
    mod = _load()
    paired = {
        "latencies_ms": [100.0, 200.0, 300.0],
        "played_ms": [1000.0, 2000.0],
        "final_n": 4,
        "playback_n": 3,
        "unpaired_finals": 1,
        "unpaired_playbacks": 0,
    }
    stats = mod.summarize(paired)
    assert stats["tts_first_packet_ms"]["n"] == 3
    assert stats["tts_first_packet_ms"]["p50"] == 200.0
    assert stats["dropped"] == 1
    report = mod.render_report(stats, Path("var/evidence"))
    assert "P50" in report and "P95" in report
    assert "王奶奶" not in report


def test_end_to_end_temp_evidence_dir(tmp_path: Path) -> None:
    mod = _load()
    (tmp_path / "transcript.jsonl").write_text(
        json.dumps(
            {
                "turn_id": "t1",
                "kind": "final",
                "occurred_at": "2026-12-13T10:00:00Z",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "playback.jsonl").write_text(
        json.dumps(
            {
                "turn_id": "t1",
                "started_at": "2026-12-13T10:00:01Z",
                "played_ms": 1500,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "stats.json"
    assert mod.main(["--evidence-dir", str(tmp_path), "--json", str(out)]) == 0
    stats = json.loads(out.read_text(encoding="utf-8"))
    assert stats["tts_first_packet_ms"]["p50"] == 1000.0
    assert stats["played_ms"]["p50"] == 1500.0


def test_missing_evidence_dir_returns_2(tmp_path: Path) -> None:
    mod = _load()
    assert mod.main(["--evidence-dir", str(tmp_path / "nope")]) == 2
