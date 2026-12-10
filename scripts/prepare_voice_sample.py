"""把任意录音（m4a/mp3/wav/amr…）转成声纹与唤醒所需的 16k 单声道 PCM16 wav。

用法：
    python scripts/prepare_voice_sample.py 我的录音.m4a 王奶奶.wav
"""

from __future__ import annotations

import argparse
import wave
from pathlib import Path

import av
from av.audio.resampler import AudioResampler

MIN_SECONDS = 6.0
MAX_SECONDS = 12.0


def convert(src: Path, dst: Path) -> float:
    container = av.open(str(src))
    stream = container.streams.audio[0]
    resampler = AudioResampler(format="s16", layout="mono", rate=16000)
    chunks: list[bytes] = []
    for frame in container.decode(stream):
        for out in resampler.resample(frame):
            chunks.append(bytes(out.planes[0]))
    container.close()
    data = b"".join(chunks)
    if not data:
        raise SystemExit("没有解出音频，换一个文件试试（或先确认录音没坏）")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(dst), "wb") as fp:
        fp.setnchannels(1)
        fp.setsampwidth(2)
        fp.setframerate(16000)
        fp.writeframes(data)
    return len(data) / 2 / 16000


def main() -> None:
    parser = argparse.ArgumentParser(description="录音转 16k 单声道 wav")
    parser.add_argument("src", help="原始录音文件，如 我的录音.m4a")
    parser.add_argument("dst", help="输出的 wav，如 王奶奶.wav")
    args = parser.parse_args()

    seconds = convert(Path(args.src), Path(args.dst))
    print(f"已转换：{args.dst}，时长 {seconds:.1f} 秒")
    if seconds < MIN_SECONDS:
        print(f"注意：偏短（建议 {MIN_SECONDS:.0f}–{MAX_SECONDS:.0f} 秒），识别会不稳，请重录")
    elif seconds > MAX_SECONDS:
        print(f"注意：偏长（建议 {MIN_SECONDS:.0f}–{MAX_SECONDS:.0f} 秒），可剪掉开头结尾")
    else:
        print("时长合适，可以注册：")
        print(
            f"  python scripts/enroll_voiceprint.py --elder-id E001 --wav {args.dst} "
            "--base-url http://127.0.0.1:8766 "
            "--token <内部令牌> --ref-secret <VOICEPRINT_REF_SECRET>"
        )


if __name__ == "__main__":
    main()
