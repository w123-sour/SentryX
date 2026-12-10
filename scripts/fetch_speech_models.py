"""下载并校验语音侧模型（KWS 唤醒 / CAMPPlus 声纹）。

地址与 sha256 固定在本文件，不从台账动态读取，避免台账被改写后下载任意文件。
已有文件哈希不符时一律报错退出，不会静默覆盖。

用法：
    python scripts/fetch_speech_models.py --what all          # 缺什么下什么
    python scripts/fetch_speech_models.py --what all --check  # 只校验，不联网
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import tarfile
import tempfile
import urllib.request
from pathlib import Path

KWS_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/kws-models/"
    "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01.tar.bz2"
)
SPEAKER_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
    "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
)

# 相对 .cache/audio-models 的路径 → sha256（登录 docs/voice-version-manifest.md）
EXPECTED: dict[str, str] = {
    "campplus/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx": (
        "e6af4d4c444f3dab01d991bb9b7d5af98eb979e329f6c8880a19d5553561ed25"
    ),
    "kws/encoder-epoch-12-avg-2-chunk-16-left-64.onnx": (
        "859cd6decc23f35e6ddb3a6ddb7172a57f6de7b54288728c2433ab94b7635c59"
    ),
    "kws/decoder-epoch-12-avg-2-chunk-16-left-64.onnx": (
        "fb581d6734511676e246e0dff2fea01b31b0913176cb3ca64576dbab0a177774"
    ),
    "kws/joiner-epoch-12-avg-2-chunk-16-left-64.onnx": (
        "fcf43a2edf687e2e1bc8a2b2cf53129d3b0d693d90dcc4202e2d53b43db6c43c"
    ),
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        for block in iter(lambda: fp.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _verify(dest: Path, what: str) -> bool:
    """校验指定前缀下的已登记文件；缺失或哈希不符都返回 False。"""
    for rel, expected in EXPECTED.items():
        if not rel.startswith(f"{what}/"):
            continue
        path = dest / rel
        if not path.is_file():
            print(f"MISSING {rel}")
            return False
        actual = _sha256(path)
        if actual != expected:
            raise SystemExit(f"HASH_MISMATCH {rel}\n  expected {expected}\n  actual   {actual}")
    return True


def _download(url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(target.suffix + ".part")
    try:
        with urllib.request.urlopen(url, timeout=180) as response, part.open("wb") as fp:
            shutil.copyfileobj(response, fp)
        part.replace(target)
    finally:
        part.unlink(missing_ok=True)


def fetch_speaker(dest: Path) -> None:
    if _verify(dest, "campplus"):
        print("CAMPPlus 已就绪，跳过")
        return
    target = dest / "campplus/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
    _download(SPEAKER_URL, target)
    if not _verify(dest, "campplus"):
        target.unlink(missing_ok=True)
        raise SystemExit("CAMPPlus 校验失败，已删除下载文件")
    print(f"CAMPPlus 下载完成：{target}")


def fetch_kws(dest: Path) -> None:
    if _verify(dest, "kws"):
        print("KWS 已就绪，跳过")
        return
    folder = dest / "kws"
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "kws.tar.bz2"
        _download(KWS_URL, archive)
        extracted = Path(tmp) / "extract"
        with tarfile.open(archive, "r:bz2") as tar:
            tar.extractall(extracted, filter="data")
        root = next(path for path in extracted.iterdir() if path.is_dir())
        folder.mkdir(parents=True, exist_ok=True)
        for item in root.iterdir():
            shutil.move(str(item), str(folder / item.name))
    if not _verify(dest, "kws"):
        raise SystemExit("KWS 校验失败，请删除 .cache/audio-models/kws 后重试")
    print(f"KWS 下载完成：{folder}")


def main() -> None:
    parser = argparse.ArgumentParser(description="下载 / 校验 KWS 与 CAMPPlus 模型")
    parser.add_argument("--what", choices=["kws", "speaker", "all"], default="all")
    parser.add_argument("--dest", default=".cache/audio-models")
    parser.add_argument("--check", action="store_true", help="只校验，不下载")
    args = parser.parse_args()
    dest = Path(args.dest)

    if args.check:
        ok = all(_verify(dest, what) for what in ("kws", "campplus"))
        print("RESULT:", "PASS" if ok else "FAIL")
        raise SystemExit(0 if ok else 1)

    if args.what in ("speaker", "all"):
        fetch_speaker(dest)
    if args.what in ("kws", "all"):
        fetch_kws(dest)
    print("DONE")


if __name__ == "__main__":
    main()
