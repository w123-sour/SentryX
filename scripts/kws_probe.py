"""离线验证唤醒词：把一段 wav 喂给 KWS，打印是否命中与耗时。

用法：
    python scripts/kws_probe.py --wav 样本.wav
    python scripts/kws_probe.py --wav 样本.wav --keywords .cache/audio-models/kws/test_keywords.txt
"""

from __future__ import annotations

import argparse
import time
import wave
from pathlib import Path

import numpy as np
import sherpa_onnx

DEFAULT_DIR = Path(".cache/audio-models/kws")
DEFAULT_KEYWORDS = Path("scripts/fixtures/kws_keywords.txt")
ENCODER = "encoder-epoch-12-avg-2-chunk-16-left-64.onnx"
DECODER = "decoder-epoch-12-avg-2-chunk-16-left-64.onnx"
JOINER = "joiner-epoch-12-avg-2-chunk-16-left-64.onnx"


def read_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as fp:
        if fp.getsampwidth() != 2:
            raise SystemExit("只支持 16-bit PCM wav")
        rate = fp.getframerate()
        raw = fp.readframes(fp.getnframes())
    samples = np.frombuffer(raw, dtype="<i2").astype("float32") / 32768.0
    return samples, rate


def main() -> None:
    parser = argparse.ArgumentParser(description="KWS 唤醒词离线验证")
    parser.add_argument("--wav", required=True)
    parser.add_argument("--model-dir", default=str(DEFAULT_DIR))
    parser.add_argument("--keywords", default=str(DEFAULT_KEYWORDS))
    parser.add_argument("--threshold", type=float, default=0.25)
    args = parser.parse_args()

    model_dir = Path(args.model_dir).resolve()
    kws = sherpa_onnx.KeywordSpotter(
        tokens=str(model_dir / "tokens.txt"),
        encoder=str(model_dir / ENCODER),
        decoder=str(model_dir / DECODER),
        joiner=str(model_dir / JOINER),
        num_threads=1,
        keywords_file=str(Path(args.keywords).resolve()),
        keywords_score=1.0,
        keywords_threshold=args.threshold,
        provider="cpu",
    )

    samples, rate = read_wav(Path(args.wav))
    if rate != 16000:
        raise SystemExit(f"采样率必须 16k，当前 {rate}")

    stream = kws.create_stream()
    started = time.monotonic()
    hits: list[str] = []
    # 按 3200 采样（200 ms）分块喂，模拟流式
    for start in range(0, len(samples), 3200):
        stream.accept_waveform(16000, samples[start : start + 3200])
        while kws.is_ready(stream):
            kws.decode_stream(stream)
        text = kws.get_result(stream)
        if text:
            hits.append(text)
            kws.reset_stream(stream)
    elapsed = (time.monotonic() - started) * 1000

    print(f"hits={hits} elapsed_ms={elapsed:.1f} audio_ms={len(samples) / 16:.1f}")
    print("RESULT:", "PASS" if hits else "NO_HIT")


if __name__ == "__main__":
    main()
