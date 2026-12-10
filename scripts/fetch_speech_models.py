"""下载语音侧模型（KWS 唤醒 / CAMPPlus 声纹），带体积与哈希打印。

用法：
    python scripts/fetch_speech_models.py --what kws
    python scripts/fetch_speech_models.py --what speaker
    python scripts/fetch_speech_models.py --what all --dest .cache/audio-models
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import tarfile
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


def _download(url: str, target: Path) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=120) as response, target.open("wb") as fp:
        shutil.copyfileobj(response, fp)
    return target


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fp:
        for block in iter(lambda: fp.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch_kws(dest: Path) -> None:
    archive = dest / "kws" / "model.tar.bz2"
    _download(KWS_URL, archive)
    with tarfile.open(archive, "r:bz2") as tar:
        tar.extractall(dest / "kws", filter="data")
    archive.unlink()
    folder = next(path for path in (dest / "kws").iterdir() if path.is_dir())
    for item in folder.iterdir():
        shutil.move(str(item), str(dest / "kws" / item.name))
    folder.rmdir()
    for onnx in sorted((dest / "kws").glob("*.onnx")):
        print(f"KWS {onnx.name} {onnx.stat().st_size} {_sha256(onnx)}")


def fetch_speaker(dest: Path) -> None:
    target = dest / "campplus" / "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"
    _download(SPEAKER_URL, target)
    print(f"SPEAKER {target.name} {target.stat().st_size} {_sha256(target)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="下载 KWS / CAMPPlus 模型")
    parser.add_argument("--what", choices=["kws", "speaker", "all"], default="all")
    parser.add_argument("--dest", default=".cache/audio-models")
    args = parser.parse_args()
    dest = Path(args.dest)
    if args.what in ("kws", "all"):
        fetch_kws(dest)
    if args.what in ("speaker", "all"):
        fetch_speaker(dest)
    print("DONE")


if __name__ == "__main__":
    main()
