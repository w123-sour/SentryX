#!/usr/bin/env python
"""按台账下载/校验语音模型，让 clone 之后一条命令就绪。

台账是 `docs/voice-models.md` 第 2 节那张表（文件 / 字节数 / SHA256），
本脚本不复制哈希，只解析那张表，保证"表说哪份就是哪份"。

    # 只检查，不下载
    python scripts/fetch_voice_models.py --check

    # 缺则下、有则校验（dev.ps1 / dev.sh 会替你调）
    python scripts/fetch_voice_models.py

退出码：
  0  全部就绪且与台账一致
  2  文件在、但字节数或哈希与台账不符（不覆盖，把两个值都打出来）
  1  下载失败 / 台账里找不到该文件 / 没有可下载地址

模型体积大、许可受限，按项目约定不入 Git（`var/` 已在 .gitignore），
所以"clone 就能用"靠的是这张表 + 固定下载地址，不是把二进制塞进仓库。
"""

from __future__ import annotations

import argparse
import hashlib
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LEDGER = ROOT / "docs" / "voice-models.md"

# 固定下载地址：与台账里的哈希一一对应，改地址等于换权重，必须同时改台账
SOURCES: dict[str, str] = {
    "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx": (
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
        "speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
    ),
    "ten-vad.onnx": (
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/vad-models/ten-vad.onnx"
    ),
}

# | `sherpa-onnx/xxx.onnx` | 28,281,138 字节 | `f682b51…` |
_ROW = re.compile(r"\|\s*`([^`]+\.onnx)`\s*\|\s*([\d,]+)\s*字节\s*\|\s*`([0-9a-f]{64})`\s*\|")


def parse_ledger(path: Path) -> dict[str, tuple[str, int, str]]:
    """文件名 → (台账内相对路径, 字节数, sha256)。"""
    text = path.read_text(encoding="utf-8")
    rows: dict[str, tuple[str, int, str]] = {}
    for match in _ROW.finditer(text):
        rel, size, digest = match.group(1), match.group(2), match.group(3)
        rows[Path(rel).name] = (rel, int(size.replace(",", "")), digest)
    return rows


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    print(f"  下载 {url}")
    with urllib.request.urlopen(url, timeout=60) as resp, part.open("wb") as fp:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            fp.write(chunk)
            done += len(chunk)
            if total:
                print(f"\r  {done / 1048576:.1f}/{total / 1048576:.1f} MB", end="")
    print()
    part.replace(dest)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="下载/校验语音模型（以 docs/voice-models.md 为准）"
    )
    parser.add_argument("--dest", default=str(ROOT / "var" / "models"), help="模型目录")
    parser.add_argument("--only", default="", help="只处理某个文件名（如 campplus 关键字）")
    parser.add_argument("--check", action="store_true", help="只校验，不下载")
    parser.add_argument("--force", action="store_true", help="哈希不符也覆盖重下")
    args = parser.parse_args(argv)

    if not LEDGER.is_file():
        print(f"台账不存在：{LEDGER}")
        return 1
    rows = parse_ledger(LEDGER)
    if not rows:
        print("台账里没解析到模型行（期望 | `sherpa-onnx/x.onnx` | 字节数 字节 | `sha256` |）")
        return 1

    dest_dir = Path(args.dest)
    worst = 0
    for name, (rel, size, digest) in sorted(rows.items()):
        if args.only and args.only not in name:
            continue
        target = dest_dir / name
        print(f"[{name}] 台账：{size:,} 字节 {digest[:12]}…（{rel}）")
        if target.is_file():
            actual_size = target.stat().st_size
            actual = sha256_of(target)
            if actual_size == size and actual == digest:
                print("  已就绪，与台账一致")
                continue
            print(f"  与台账不符：{actual_size:,} 字节 {actual[:12]}…")
            worst = max(worst, 2)
            if not args.force:
                print("  不覆盖。要按台账重下加 --force；若要改用本地这份，先让维护人更新台账")
                continue
        elif args.check:
            print("  缺失")
            worst = max(worst, 2)
            continue

        url = SOURCES.get(name)
        if not url:
            print("  台账里有、但没有登记下载地址：请手工放入，或补 SOURCES")
            worst = max(worst, 1)
            continue
        try:
            _download(url, target)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"  下载失败：{exc}")
            print(f"  手工放一份到 {target} 也可，脚本会重新校验")
            worst = max(worst, 1)
            continue
        actual_size, actual = target.stat().st_size, sha256_of(target)
        if actual_size == size and actual == digest:
            print("  下载完成，与台账一致")
        else:
            print(f"  下载完成但与台账不符：{actual_size:,} 字节 {actual}")
            print("  说明这个下载地址给的已不是台账那份，需要维护人核对台账或换地址")
            worst = max(worst, 2)

    if worst == 0:
        print("\nRESULT: OK（模型齐备且与台账一致）")
    elif worst == 2:
        print("\nRESULT: MISMATCH（文件在，但与台账不符；不阻断开发，但不能当已复核证据）")
    else:
        print("\nRESULT: ERROR（下载失败或缺少登记地址）")
    return worst


if __name__ == "__main__":
    sys.exit(main())
