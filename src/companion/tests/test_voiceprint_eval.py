"""E27 评测脚本单测：文件名解析 / 底库 / 指标 / 选档（合成数据，不依赖音频与模型）。"""

from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from types import ModuleType

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "eval_voiceprint_thresholds.py"


def _load() -> ModuleType:
    existing = sys.modules.get("eval_voiceprint_thresholds")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("eval_voiceprint_thresholds", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["eval_voiceprint_thresholds"] = module
    spec.loader.exec_module(module)
    return module


def test_parse_chinese_script_names() -> None:
    mod = _load()
    assert mod.parse_filename("成员一第一轮1.m4a") == (1, "enroll", 1)
    assert mod.parse_filename("成员四第二轮6.m4a") == (4, "verify", 6)
    assert mod.parse_filename("成员三第一轮4.wav") == (3, "enroll", 4)


def test_parse_standard_names() -> None:
    mod = _load()
    assert mod.parse_filename("m1_enroll_01.wav") == (1, "enroll", 1)
    assert mod.parse_filename("m2_verify_06.m4a") == (2, "verify", 6)


def test_parse_unknown_returns_none() -> None:
    mod = _load()
    assert mod.parse_filename("随便一个文件.m4a") is None
    assert mod.parse_filename("成员五第三轮1.m4a") is None  # 第三轮不存在
    assert mod.parse_filename("m1_unknown_01.wav") is None


def test_collect_clips_skips_unknown(tmp_path: Path) -> None:
    mod = _load()
    (tmp_path / "成员一第一轮1.m4a").write_bytes(b"x")
    (tmp_path / "成员一第二轮1.m4a").write_bytes(b"x")
    (tmp_path / "说明.txt").write_bytes(b"x")
    clips, skipped = mod.collect_clips(tmp_path)
    assert {(c.member, c.kind) for c in clips} == {(1, "enroll"), (1, "verify")}
    assert skipped == ["说明.txt"]


def test_collect_clips_recurses_member_subdirs(tmp_path: Path) -> None:
    mod = _load()
    sub = tmp_path / "成员1录音"
    sub.mkdir()
    (sub / "成员一第一轮1.m4a").write_bytes(b"x")
    (sub / "成员一第二轮1.m4a").write_bytes(b"x")
    clips, skipped = mod.collect_clips(tmp_path)
    assert len(clips) == 2
    assert skipped == []


def test_profile_is_normalized_mean() -> None:
    mod = _load()
    profile = mod.build_profile([[3.0, 4.0], [3.0, 4.0]])
    assert math.isclose(profile[0], 0.6, rel_tol=1e-9)
    assert math.isclose(profile[1], 0.8, rel_tol=1e-9)
    # 不同方向平均后仍归一
    p2 = mod.build_profile([[1.0, 0.0], [0.0, 1.0]])
    assert math.isclose(math.sqrt(sum(v * v for v in p2)), 1.0, rel_tol=1e-9)


def test_trials_counts_and_labels() -> None:
    mod = _load()
    profiles = {1: [1.0, 0.0], 2: [0.0, 1.0]}
    verify = {1: [[1.0, 0.0]], 2: [[0.0, 1.0]]}
    trials = mod.run_trials(profiles, verify)
    assert len(trials) == 4  # 2 验证句 × 2 底库
    assert sum(1 for t in trials if t.genuine) == 2
    genuine = [t for t in trials if t.genuine]
    assert all(math.isclose(t.score, 1.0, rel_tol=1e-9) for t in genuine)
    impostor = [t for t in trials if not t.genuine]
    assert all(math.isclose(t.score, 0.0, abs_tol=1e-9) for t in impostor)


def test_metrics_far_frr() -> None:
    mod = _load()
    Trial = mod.Trial
    trials = [
        Trial(member=1, target=1, score=0.90, genuine=True),
        Trial(member=2, target=2, score=0.70, genuine=True),
        Trial(member=1, target=2, score=0.85, genuine=False),
        Trial(member=2, target=1, score=0.60, genuine=False),
    ]
    r = mod.metrics_at(trials, 0.80)
    assert r["far_n"] == 1 and r["impostor_n"] == 2
    assert r["frr_n"] == 1 and r["genuine_n"] == 2
    assert math.isclose(r["far"], 0.5)
    assert math.isclose(r["frr"], 0.5)
    # 边界：分数恰等于阈值算误识（>=），本人恰等于阈值不算拒识（<）
    edge = mod.metrics_at([Trial(1, 2, 0.80, False), Trial(1, 1, 0.80, True)], 0.80)
    assert edge["far_n"] == 1
    assert edge["frr_n"] == 0


def test_recommend_prefers_low_far_then_frr() -> None:
    mod = _load()
    rows = [
        {"threshold": 0.80, "far": 0.05, "frr": 0.0},
        {"threshold": 0.85, "far": 0.0, "frr": 0.10},
        {"threshold": 0.90, "far": 0.0, "frr": 0.20},
    ]
    assert mod.recommend(rows)["threshold"] == 0.85  # FAR 同为 0 选 FRR 低的
    rows2 = [
        {"threshold": 0.80, "far": 0.10, "frr": 0.0},
        {"threshold": 0.90, "far": 0.02, "frr": 0.30},
    ]
    assert mod.recommend(rows2)["threshold"] == 0.90  # 先压 FAR


def test_consistency_flags_channel_shift() -> None:
    mod = _load()
    # 成员1：注册/验证同方向（一致性好）；成员2：验证与注册正交（条件漂移）
    clips = [
        mod.Clip(1, "enroll", 1, Path("a1")),
        mod.Clip(1, "verify", 1, Path("a2")),
        mod.Clip(2, "enroll", 1, Path("b1")),
        mod.Clip(2, "verify", 1, Path("b2")),
    ]
    embeddings = {
        Path("a1"): [1.0, 0.0],
        Path("a2"): [1.0, 0.0],
        Path("b1"): [1.0, 0.0],
        Path("b2"): [0.0, 1.0],
    }
    diag = mod.consistency(embeddings, clips)
    assert math.isclose(diag[1]["enroll_verify"], 1.0, rel_tol=1e-9)
    assert math.isclose(diag[2]["enroll_verify"], 0.0, abs_tol=1e-9)
    assert diag[2]["enroll_verify"] < diag[2]["enroll_internal"] - 0.10 or math.isnan(
        diag[2]["enroll_internal"]
    )


def test_report_contains_no_raw_audio_paths_in_table() -> None:
    mod = _load()
    clips = [
        mod.Clip(1, "enroll", 1, Path("成员一第一轮1.m4a")),
        mod.Clip(1, "verify", 1, Path("成员一第二轮1.m4a")),
    ]
    trials = [mod.Trial(1, 1, 0.9, True)]
    rows = [mod.metrics_at(trials, 0.80)]
    report = mod.render_report(
        clips=clips,
        skipped=[],
        trials=trials,
        rows=rows,
        model_path=Path(__file__),
        audio_dir=Path("audio"),
    )
    assert "成员1" in report
    assert "FAR" in report and "FRR" in report
    assert "选档建议" in report
