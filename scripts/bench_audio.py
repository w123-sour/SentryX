"""语音链路性能基准：判断本机能否承载本地 ASR / TTS。

用法（项目根目录）：
    uv sync --extra dev --extra audio
    uv run --extra audio python scripts/bench_audio.py

首次运行会自动从 hf-mirror.com 下载约 350MB 模型到 .cache/audio-models/（已 gitignore），
之后复用缓存，几秒跑完。加 --skip-download 可只用已有缓存离线跑。

判定口径：RTF = 处理耗时 / 音频时长。
    RTF <= 0.5  可用
    0.5 ~ 1.0   只能做分段识别，不能流式
    > 1.0       本机承载不了，需换更小模型或改用 GPU
"""

from __future__ import annotations

import argparse
import os
import platform
import subprocess
import sys
import time
import urllib.request
import wave
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache" / "audio-models"
MIRROR = "https://hf-mirror.com"
THREADS = 4  # 实测最佳点；线程开到 CPU 上限反而更慢

ZIP_REPO = "csukuangfj/sherpa-onnx-streaming-zipformer-zh-14M-2023-02-23"
SV_REPO = "csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17"
MATCHA_REPO = "csukuangfj/matcha-icefall-zh-baker"
VOC_REPO = "csukuangfj/sherpa-onnx-hifigan"

DICT_FILES = [
    "dict/jieba.dict.utf8",
    "dict/hmm_model.utf8",
    "dict/user.dict.utf8",
    "dict/idf.utf8",
    "dict/stop_words.utf8",
    "dict/pos_dict/char_state_tab.utf8",
    "dict/pos_dict/prob_emit.utf8",
    "dict/pos_dict/prob_start.utf8",
    "dict/pos_dict/prob_trans.utf8",
]

# (仓库, 仓库内路径, 缓存内相对路径)
MANIFEST: list[tuple[str, str, str]] = [
    (ZIP_REPO, "encoder-epoch-99-avg-1.int8.onnx", "zipformer/encoder.onnx"),
    (ZIP_REPO, "decoder-epoch-99-avg-1.int8.onnx", "zipformer/decoder.onnx"),
    (ZIP_REPO, "joiner-epoch-99-avg-1.int8.onnx", "zipformer/joiner.onnx"),
    (ZIP_REPO, "tokens.txt", "zipformer/tokens.txt"),
    (ZIP_REPO, "test_wavs/0.wav", "zipformer/sample.wav"),
    (SV_REPO, "model.int8.onnx", "sensevoice/model.onnx"),
    (SV_REPO, "tokens.txt", "sensevoice/tokens.txt"),
    (MATCHA_REPO, "model-steps-3.onnx", "matcha/acoustic.onnx"),
    (MATCHA_REPO, "tokens.txt", "matcha/tokens.txt"),
    (MATCHA_REPO, "lexicon.txt", "matcha/lexicon.txt"),
    (MATCHA_REPO, "date.fst", "matcha/date.fst"),
    (MATCHA_REPO, "number.fst", "matcha/number.fst"),
    (MATCHA_REPO, "phone.fst", "matcha/phone.fst"),
    (VOC_REPO, "hifigan_v2.onnx", "matcha/vocoder.onnx"),
    *[(MATCHA_REPO, f, f"matcha/{f}") for f in DICT_FILES],
]

TTS_TEXT = "王奶奶，该吃降压药了，一次一片，记得用温水送服。今天天气不错，要不要听段越剧？"


def hardware_info() -> str:
    """打印机器信息，便于队友之间横向对比。"""
    import psutil

    vm = psutil.virtual_memory()
    lines = [
        f"系统: {platform.system()} {platform.release()}",
        f"CPU: {platform.processor() or '未知'}  逻辑核心 {os.cpu_count()}",
        f"内存: {vm.total / 1024**3:.1f} GB 总量 / {vm.available / 1024**3:.1f} GB 可用",
    ]
    if platform.system() == "Windows":
        ps = (
            Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        )
        exe = str(ps) if ps.exists() else "powershell"
        try:
            out = subprocess.run(
                [exe, "-NoProfile", "-Command", "(Get-CimInstance Win32_VideoController).Name"],
                capture_output=True,
                text=True,
                timeout=25,
                check=False,
            ).stdout
            gpus = [ln.strip() for ln in out.splitlines() if ln.strip()]
            if gpus:
                lines.append("显卡: " + " / ".join(gpus))
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            ).stdout
            gpus = [ln.strip() for ln in out.splitlines() if ln.strip()]
            if gpus:
                lines.append("显卡: " + " / ".join(gpus))
        except (OSError, subprocess.SubprocessError):
            pass
    return "\n".join(lines)


def _curl() -> str | None:
    """优先用 curl：支持断点续传，大文件在弱网下比 urllib 稳得多。"""
    import shutil

    found = shutil.which("curl")
    if found:
        return found
    win = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "curl.exe"
    return str(win) if win.exists() else None


def _fetch(url: str, dest: Path) -> bool:
    curl = _curl()
    if curl:
        for _ in range(4):
            subprocess.run(
                [
                    curl,
                    "-sSL",
                    "-C",
                    "-",
                    "--retry",
                    "2",
                    "--retry-delay",
                    "2",
                    "--connect-timeout",
                    "15",
                    "--max-time",
                    "900",
                    "-o",
                    str(dest),
                    url,
                ],
                capture_output=True,
                timeout=1000,
                check=False,
            )
            if dest.exists() and dest.stat().st_size > 0:
                return True
            time.sleep(2)
        return False
    for _ in range(4):
        try:
            with urllib.request.urlopen(url, timeout=60) as resp:
                dest.write_bytes(resp.read())
            if dest.stat().st_size > 0:
                return True
        except OSError:
            time.sleep(2)
    return False


def ensure_models(skip_download: bool) -> bool:
    """缺哪个补哪个；已存在且非空则跳过。返回是否全部就绪。"""
    missing = [
        (repo, remote, local)
        for repo, remote, local in MANIFEST
        if not (CACHE / local).exists() or (CACHE / local).stat().st_size == 0
    ]
    if not missing:
        print(f"模型缓存就绪: {CACHE}\n")
        return True
    if skip_download:
        print(f"缺少 {len(missing)} 个模型文件，且指定了 --skip-download，退出。")
        return False

    total_mb = 0.0
    print(f"需下载 {len(missing)} 个文件（约 350MB），源: {MIRROR}\n")
    for repo, remote, local in missing:
        dest = CACHE / local
        dest.parent.mkdir(parents=True, exist_ok=True)
        url = f"{MIRROR}/{repo}/resolve/main/{remote}"
        if _fetch(url, dest):
            mb = dest.stat().st_size / 1024**2
            total_mb += mb
            print(f"  OK  {local}  {mb:.2f} MB")
        else:
            print(f"  FAIL {local}（网络问题，重跑本脚本会断点续传）")
            return False
    print(f"\n下载完成，共 {total_mb:.1f} MB\n")
    return True


def load_wav(path: Path) -> tuple[Any, int]:
    import numpy as np
    import soundfile as sf

    data, sr = sf.read(str(path), dtype="float32", always_2d=False)
    if data.ndim > 1:
        data = data.mean(axis=1)
    if sr != 16000:
        idx = np.linspace(0, len(data) - 1, int(len(data) * 16000 / sr))
        data = np.interp(idx, np.arange(len(data)), data).astype(np.float32)
        sr = 16000
    return data, sr


def save_wav(path: Path, samples: Any, sample_rate: int) -> None:
    import numpy as np

    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes((np.asarray(samples) * 32767).astype(np.int16).tobytes())


def bench_streaming_asr(rows: list[dict[str, Any]]) -> None:
    import sherpa_onnx

    d = CACHE / "zipformer"
    t0 = time.perf_counter()
    rec = sherpa_onnx.OnlineRecognizer.from_transducer(
        encoder=str(d / "encoder.onnx"),
        decoder=str(d / "decoder.onnx"),
        joiner=str(d / "joiner.onnx"),
        tokens=str(d / "tokens.txt"),
        num_threads=THREADS,
        provider="cpu",
        sample_rate=16000,
        feature_dim=80,
        decoding_method="greedy_search",
    )
    init = time.perf_counter() - t0
    samples, sr = load_wav(d / "sample.wav")
    dur = len(samples) / sr
    stream = rec.create_stream()
    chunk = int(0.1 * sr)
    t0 = time.perf_counter()
    for i in range(0, len(samples), chunk):
        stream.accept_waveform(sr, samples[i : i + chunk])
        while rec.is_ready(stream):
            rec.decode_stream(stream)
    stream.input_finished()
    while rec.is_ready(stream):
        rec.decode_stream(stream)
    elapsed = time.perf_counter() - t0
    rows.append(
        {
            "name": "流式ASR zipformer-14M",
            "init": init,
            "proc": elapsed,
            "dur": dur,
            "note": rec.get_result(stream)[:24],
        }
    )


def bench_sensevoice(rows: list[dict[str, Any]]) -> None:
    import sherpa_onnx

    d = CACHE / "sensevoice"
    t0 = time.perf_counter()
    rec = sherpa_onnx.OfflineRecognizer.from_sense_voice(
        model=str(d / "model.onnx"),
        tokens=str(d / "tokens.txt"),
        num_threads=THREADS,
        use_itn=True,
        provider="cpu",
    )
    init = time.perf_counter() - t0
    samples, sr = load_wav(CACHE / "zipformer" / "sample.wav")
    dur = len(samples) / sr
    lat: list[float] = []
    text = ""
    for _ in range(5):
        s = rec.create_stream()
        s.accept_waveform(sr, samples)
        t0 = time.perf_counter()
        rec.decode_stream(s)
        lat.append(time.perf_counter() - t0)
        text = s.result.text
    rows.append(
        {
            "name": "分段ASR SenseVoice-int8",
            "init": init,
            "proc": sum(lat) / len(lat),
            "dur": dur,
            "note": text[:24],
        }
    )


def bench_matcha(rows: list[dict[str, Any]]) -> None:
    import sherpa_onnx

    d = CACHE / "matcha"
    fsts = ",".join(str(d / n) for n in ("date.fst", "phone.fst", "number.fst"))
    t0 = time.perf_counter()
    tts = sherpa_onnx.OfflineTts(
        sherpa_onnx.OfflineTtsConfig(
            model=sherpa_onnx.OfflineTtsModelConfig(
                matcha=sherpa_onnx.OfflineTtsMatchaModelConfig(
                    acoustic_model=str(d / "acoustic.onnx"),
                    vocoder=str(d / "vocoder.onnx"),
                    lexicon=str(d / "lexicon.txt"),
                    tokens=str(d / "tokens.txt"),
                    dict_dir=str(d / "dict"),
                ),
                num_threads=THREADS,
                provider="cpu",
            ),
            rule_fsts=fsts,
            max_num_sentences=1,
        )
    )
    init = time.perf_counter() - t0
    first: list[float] = []
    t_start = time.perf_counter()

    def on_chunk(_samples: Any, _progress: float) -> int:
        if not first:
            first.append(time.perf_counter() - t_start)
        return 1

    audio = tts.generate(TTS_TEXT, sid=0, speed=1.0, callback=on_chunk)
    total = time.perf_counter() - t_start
    dur = len(audio.samples) / audio.sample_rate
    out = ROOT / ".cache" / "bench_tts_matcha.wav"
    save_wav(out, audio.samples, audio.sample_rate)
    rows.append(
        {
            "name": "TTS matcha+hifigan",
            "init": init,
            "proc": total,
            "dur": dur,
            "note": f"首块 {first[0] * 1000:.0f}ms" if first else "无分块回调",
        }
    )
    print(f"合成样例已存: {out}")


def verdict(rtf: float) -> str:
    if rtf <= 0.5:
        return "可用"
    if rtf <= 1.0:
        return "只能分段"
    return "承载不了"


def main() -> int:
    parser = argparse.ArgumentParser(description="本地 ASR/TTS 性能基准")
    parser.add_argument("--skip-download", action="store_true", help="只用已有缓存，不联网")
    args = parser.parse_args()

    try:
        import numpy  # noqa: F401
        import psutil  # noqa: F401
        import sherpa_onnx  # noqa: F401
        import soundfile  # noqa: F401
    except ImportError:
        print("缺少依赖，请先执行: uv sync --extra dev --extra audio")
        return 1

    print(hardware_info())
    print(f"推理线程数: {THREADS}\n")
    if not ensure_models(args.skip_download):
        return 1

    rows: list[dict[str, Any]] = []
    for fn in (bench_streaming_asr, bench_sensevoice, bench_matcha):
        try:
            fn(rows)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"{fn.__name__} 失败: {exc}")

    print("\n" + "=" * 88)
    print(f"{'项目':<26}{'加载s':>8}{'处理s':>8}{'音频s':>8}{'RTF':>8}{'判定':>10}  备注")
    for r in rows:
        rtf = r["proc"] / r["dur"]
        print(
            f"{r['name']:<26}{r['init']:>8.2f}{r['proc']:>8.2f}{r['dur']:>8.2f}"
            f"{rtf:>8.3f}{verdict(rtf):>10}  {r['note']}"
        )
    print("=" * 88)
    print("把上面这段连同机器信息发到群里，作为语音选型的依据。")
    print("注意：请在开着 Docker 与浏览器的真实状态下测，空机数据不作数。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
