"""M-02 语音时延取证报告：读证据 JSONL，按 turn_id 配对转写与播放回执。

输出两项指标的 P50/P95 + 样本量 + 丢弃样本数：
- TTS 首包延迟：final 转写 occurred_at → 播放 started_at（毫秒）
- 播报时长：播放回执 played_ms（毫秒）

只用标准库，CI 无 audio extra 也能跑。证据里只有定位/计时字段，
报告不输出姓名、房间号或原文。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


def parse_ts(value: Any) -> datetime | None:
    """ISO8601 →  aware datetime；解析失败返回 None（该样本丢弃）。"""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt


def percentile(values: list[float], p: float) -> float | None:
    """线性插值百分位（p 取 0~1）；空样本返回 None。"""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    idx = (len(ordered) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return ordered[lo] * (1 - frac) + ordered[hi] * frac


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            records.append(obj)
    return records


def pair_turns(
    transcripts: list[dict[str, Any]], playbacks: list[dict[str, Any]]
) -> dict[str, Any]:
    """按 turn_id 配对 final 转写与播放回执，计算时延样本。

    同一 turn 多条播放回执取第一条；partial 不参与配对。
    返回 latencies_ms / played_ms 样本列表与丢弃计数。
    """
    finals: dict[str, datetime] = {}
    for rec in transcripts:
        if rec.get("kind") != "final":
            continue
        turn_id = rec.get("turn_id")
        ts = parse_ts(rec.get("occurred_at"))
        if isinstance(turn_id, str) and turn_id and ts is not None:
            finals.setdefault(turn_id, ts)

    first_playback: dict[str, dict[str, Any]] = {}
    for rec in playbacks:
        turn_id = rec.get("turn_id")
        if isinstance(turn_id, str) and turn_id:
            first_playback.setdefault(turn_id, rec)

    latencies: list[float] = []
    played: list[float] = []
    unpaired_finals = 0
    for turn_id, final_ts in finals.items():
        play_rec = first_playback.get(turn_id)
        if play_rec is None:
            unpaired_finals += 1
            continue
        started = parse_ts(play_rec.get("started_at"))
        if started is not None:
            latencies.append((started - final_ts).total_seconds() * 1000.0)
        ms = play_rec.get("played_ms")
        if isinstance(ms, int) and ms >= 0:
            played.append(float(ms))

    unpaired_playbacks = sum(1 for t in first_playback if t not in finals)
    return {
        "latencies_ms": latencies,
        "played_ms": played,
        "final_n": len(finals),
        "playback_n": len(first_playback),
        "unpaired_finals": unpaired_finals,
        "unpaired_playbacks": unpaired_playbacks,
    }


def summarize(paired: dict[str, Any]) -> dict[str, Any]:
    lat = paired["latencies_ms"]
    played = paired["played_ms"]
    return {
        "tts_first_packet_ms": {
            "n": len(lat),
            "p50": percentile(lat, 0.50),
            "p95": percentile(lat, 0.95),
        },
        "played_ms": {
            "n": len(played),
            "p50": percentile(played, 0.50),
            "p95": percentile(played, 0.95),
        },
        "final_n": paired["final_n"],
        "playback_n": paired["playback_n"],
        "dropped": paired["unpaired_finals"] + paired["unpaired_playbacks"],
    }


def _fmt(value: float | None) -> str:
    return f"{value:.0f}" if value is not None else "—"


def render_report(stats: dict[str, Any], evidence_dir: Path) -> str:
    tts = stats["tts_first_packet_ms"]
    played = stats["played_ms"]
    lines = [
        "# M-02 语音时延取证报告",
        "",
        f"证据目录：`{evidence_dir}`",
        "",
        "| 指标 | 样本量 | P50 (ms) | P95 (ms) |",
        "| --- | --- | --- | --- |",
        f"| TTS 首包延迟 | {tts['n']} | {_fmt(tts['p50'])} | {_fmt(tts['p95'])} |",
        f"| 播报时长 played_ms | {played['n']} | {_fmt(played['p50'])} | {_fmt(played['p95'])} |",
        "",
        f"final 转写 {stats['final_n']} 条，播放回执 {stats['playback_n']} 条，"
        f"丢弃（无配对）{stats['dropped']} 条。",
        "",
        "口径：同一 turn 多条播放回执取第一条；partial 不参与配对；"
        "时间戳缺失或非法的样本计入丢弃。报告只含定位/计时字段，不含身份与原文。",
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="M-02 语音时延取证报告")
    parser.add_argument("--evidence-dir", type=Path, default=Path("var/evidence"))
    parser.add_argument("--json", type=Path, default=None, help="可选：统计结果 JSON 输出路径")
    args = parser.parse_args(argv)

    transcripts = load_jsonl(args.evidence_dir / "transcript.jsonl")
    playbacks = load_jsonl(args.evidence_dir / "playback.jsonl")
    if not transcripts and not playbacks:
        print(f"证据目录无数据：{args.evidence_dir}", file=sys.stderr)
        return 2
    stats = summarize(pair_turns(transcripts, playbacks))
    print(render_report(stats, args.evidence_dir))
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
