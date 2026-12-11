"""72h 原始音频清理单测：从文件加载脚本，验证删除边界与审计留痕。

不碰真实 var/ —— 全部在 tmp_path 里造文件、改 mtime。
"""

from __future__ import annotations

import importlib.util
import json
import time
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "cleanup_audio.py"


@pytest.fixture(scope="module")
def cleanup() -> ModuleType:
    spec = importlib.util.spec_from_file_location("cleanup_audio", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _age_file(path: Path, hours: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"RIFF fake audio")
    old = time.time() - hours * 3600
    import os

    os.utime(path, (old, old))


def _audit_rows(audit: Path) -> list[dict[str, object]]:
    if not audit.exists():
        return []
    return [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line]


def test_73h_old_audio_deleted_with_audit(cleanup: ModuleType, tmp_path: Path) -> None:
    """验收主例：73h 旧音频被删、删前留审计；摘要/脱敏文本保留。"""
    root = tmp_path / "raw"
    audit = tmp_path / "audit.jsonl"
    old = root / "old.wav"
    summary = root / "summary.json"
    _age_file(old, 73)
    summary.parent.mkdir(parents=True, exist_ok=True)
    summary.write_text('{"mood":"ok"}', encoding="utf-8")
    old_time = summary.stat().st_mtime

    count = cleanup.sweep_once(root, 72, audit, dry_run=False)  # type: ignore[attr-defined]

    assert count == 1
    assert not old.exists()
    assert summary.exists() and summary.stat().st_mtime == old_time
    rows = _audit_rows(audit)
    assert len(rows) == 1
    assert rows[0]["path"] == "old.wav"
    assert rows[0]["action"] == "deleted"
    assert rows[0]["age_hours"] >= 72


def test_fresh_audio_kept(cleanup: ModuleType, tmp_path: Path) -> None:
    """不到 72h 的音频不删、不记审计。"""
    root = tmp_path / "raw"
    audit = tmp_path / "audit.jsonl"
    fresh = root / "fresh.mp3"
    _age_file(fresh, 71)

    count = cleanup.sweep_once(root, 72, audit, dry_run=False)  # type: ignore[attr-defined]

    assert count == 0
    assert fresh.exists()
    assert _audit_rows(audit) == []


def test_dry_run_reports_without_deleting(cleanup: ModuleType, tmp_path: Path) -> None:
    """dry-run：报告 + 审计标 would_delete，但文件不删。"""
    root = tmp_path / "raw"
    audit = tmp_path / "audit.jsonl"
    old = root / "old.wav"
    _age_file(old, 100)

    count = cleanup.sweep_once(root, 72, audit, dry_run=True)  # type: ignore[attr-defined]

    assert count == 1
    assert old.exists()
    assert _audit_rows(audit)[0]["action"] == "would_delete"


def test_non_audio_and_nested_dirs(cleanup: ModuleType, tmp_path: Path) -> None:
    """非音频后缀不碰；嵌套目录里的过期音频照删。"""
    root = tmp_path / "raw"
    audit = tmp_path / "audit.jsonl"
    old_audio = root / "nested" / "clip.m4a"
    old_text = root / "nested" / "note.txt"
    _age_file(old_audio, 80)
    _age_file(old_text, 80)

    count = cleanup.sweep_once(root, 72, audit, dry_run=False)  # type: ignore[attr-defined]

    assert count == 1
    assert not old_audio.exists()
    assert old_text.exists()
    assert _audit_rows(audit)[0]["path"] == "nested/clip.m4a"


def test_missing_root_is_noop(cleanup: ModuleType, tmp_path: Path) -> None:
    """目录不存在（还没落盘音频）时静默跳过，不建目录也不报错。"""
    root = tmp_path / "nonexistent"
    audit = tmp_path / "audit.jsonl"
    assert cleanup.sweep_once(root, 72, audit, dry_run=False) == 0  # type: ignore[attr-defined]
    assert not audit.exists()
