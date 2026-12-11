"""原始落盘音频 72h 清理：按 mtime 删除过期音频，删前记 JSONL 审计。

业务边界（PRD §7 / SECURITY.md）：原始音频 72 小时自动删除，只保留结构化摘要与脱敏文本。
声纹向量（voiceprints）是长期落盘的另一类数据，不在本脚本范围；TTS 缓存由语音进程自管。

用法：
    python scripts/cleanup_audio.py --once --root var/audio/raw      # 扫一次
    python scripts/cleanup_audio.py --once --dry-run                 # 只报告不删
    python scripts/cleanup_audio.py --interval-hours 24              # 常驻，每 24h 一轮

审计只记相对路径/年龄/大小/动作，不写 elder_id、姓名或任何音频内容。
"""

from __future__ import annotations

import argparse
import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path

LOG = logging.getLogger("audio-cleanup")

DEFAULT_TTL_HOURS = 72
DEFAULT_ROOT = Path("var/audio/raw")
DEFAULT_AUDIT = Path("var/evidence/audio_cleanup.jsonl")
# ★ 只清原始录音类文件；结构化摘要（.json/.jsonl/.md）与脱敏文本不在内
AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".m4a", ".ogg", ".flac", ".pcm", ".aac"})


def expired_files(root: Path, ttl_hours: float, now: float | None = None) -> list[Path]:
    """★ 纯函数：列出 mtime 超过 TTL 的音频文件；目录不存在视为空。

    抽出来是为了不落盘也能单测——测试造旧文件即可验证边界。
    """
    now = time.time() if now is None else now
    if not root.exists():
        return []
    cutoff = now - ttl_hours * 3600
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file()
        and path.suffix.lower() in AUDIO_SUFFIXES
        and path.stat().st_mtime < cutoff
    )


def audit_record(path: Path, root: Path, now: float, action: str) -> dict[str, object]:
    """★ 审计记录：相对路径 + 年龄 + 字节数 + 动作，不含任何身份或文本内容。"""
    stat = path.stat()
    return {
        "at": datetime.fromtimestamp(now, tz=UTC).isoformat(),
        # ★ 统一正斜杠：审计跨 Windows/Linux 一致，且避免把本机路径分隔符写进日志
        "path": path.relative_to(root).as_posix(),
        "age_hours": round((now - stat.st_mtime) / 3600, 2),
        "bytes": stat.st_size,
        "action": action,
    }


def append_audit(audit_path: Path, record: dict[str, object]) -> None:
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with audit_path.open("a", encoding="utf-8") as fp:
        fp.write(json.dumps(record, ensure_ascii=False) + "\n")


DELETE_ATTEMPTS = 3
DELETE_RETRY_DELAY_S = 0.1


def _delete_with_retry(path: Path, *, attempts: int = DELETE_ATTEMPTS) -> tuple[bool, str | None]:
    """★ 删除带重试：文件被临时占用时短暂重试，返回 (成功, 错误信息)。

    重试耗尽仍失败不抛异常——让本轮其余文件继续处理、常驻循环不中断；
    文件还在过期列表里，下一轮会再试。失败原因写进审计，绝不记成 deleted。
    """
    last_error: str | None = None
    for attempt in range(1, attempts + 1):
        try:
            path.unlink()
            return True, None
        except OSError as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < attempts:
                time.sleep(DELETE_RETRY_DELAY_S * attempt)
    return False, last_error


def sweep_once(root: Path, ttl_hours: float, audit_path: Path, *, dry_run: bool) -> int:
    """★ 跑一轮清理；返回本轮处理（尝试）条数。

    审计字段在删除前采集（删后文件没了，stat 会失败），但 action 按删除的
    真实结果落盘：删成功 deleted、重试耗尽 delete_failed（带 error）、
    dry-run would_delete。绝不留"记了 deleted 却没删掉"的假记录。
    """
    now = time.time()
    targets = expired_files(root, ttl_hours, now=now)
    for path in targets:
        record = audit_record(path, root, now, "would_delete" if dry_run else "deleted")
        if dry_run:
            record["action"] = "would_delete"
        else:
            ok, error = _delete_with_retry(path)
            record["action"] = "deleted" if ok else "delete_failed"
            if error is not None:
                record["error"] = error
        append_audit(audit_path, record)
        LOG.info("audio cleanup: %s (%s)", record["action"], record["path"])
    return len(targets)


def main() -> None:
    parser = argparse.ArgumentParser(description="原始音频 72h 清理")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="原始音频根目录")
    parser.add_argument("--audit", type=Path, default=DEFAULT_AUDIT, help="审计 JSONL 路径")
    parser.add_argument(
        "--ttl-hours", type=float, default=DEFAULT_TTL_HOURS, help="保留小时数（默认 72）"
    )
    parser.add_argument("--dry-run", action="store_true", help="只报告不删除")
    parser.add_argument("--once", action="store_true", help="只跑一轮就退出")
    parser.add_argument(
        "--interval-hours", type=float, default=24.0, help="常驻模式两轮间隔（默认 24h）"
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    if args.once:
        count = sweep_once(args.root, args.ttl_hours, args.audit, dry_run=args.dry_run)
        LOG.info("cleanup done: %d file(s)", count)
        return

    # 常驻模式：先跑一轮，再按间隔休眠（Compose 里由调度容器调用即可）
    while True:
        count = sweep_once(args.root, args.ttl_hours, args.audit, dry_run=args.dry_run)
        LOG.info("cleanup done: %d file(s); next in %.1fh", count, args.interval_hours)
        time.sleep(args.interval_hours * 3600)


if __name__ == "__main__":
    main()
