"""L3 就绪探针：通过 FunASR 2pass WebSocket 验证 VAD + ASR。

判据：收到 mode == "2pass-offline" 且 text 非空的消息。
2pass-online 只是增量草稿，先到且可能非空，不能作为 L3 通过依据。
"""

from __future__ import annotations

import argparse
import json
import ssl
import sys
import time
import wave
from pathlib import Path
from typing import Any

from websockets.exceptions import ConnectionClosed, InvalidURI, WebSocketException
from websockets.sync.client import connect

# 探针音频入库（约 32–60 KB），保证换机器也能复跑。
DEFAULT_AUDIO = Path(__file__).resolve().parent / "fixtures" / "probe_16k.wav"
CHUNK_MS = 60


def read_pcm(path: Path) -> tuple[bytes, int]:
    """读取 WAV 的裸 PCM；校验 16 kHz / 单声道 / 16-bit，避免拿错文件做假证。"""
    with wave.open(str(path), "rb") as wav:
        if wav.getnchannels() != 1 or wav.getsampwidth() != 2:
            raise ValueError("探针音频必须是单声道 16-bit PCM WAV")
        rate = wav.getframerate()
        if rate != 16000:
            raise ValueError(f"探针音频采样率必须为 16000，实际为 {rate}")
        return wav.readframes(wav.getnframes()), rate


def is_offline_final(payload: Any) -> str:
    """只接受 2pass-offline 且 text 非空；online 草稿一律不算通过。"""
    if not isinstance(payload, dict):
        return ""
    if payload.get("mode") != "2pass-offline":
        return ""
    text = payload.get("text")
    return text.strip() if isinstance(text, str) else ""


def main() -> int:
    parser = argparse.ArgumentParser(description="FunASR 2pass L3 就绪探针")
    parser.add_argument(
        "--url",
        required=True,
        help="课堂服务地址，例如 wss://127.0.0.1:10096（不要写容器内 10095）",
    )
    parser.add_argument("--audio", type=Path, default=DEFAULT_AUDIO, help="16 kHz 单声道 WAV")
    parser.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="收尾帧发出后等待 offline 的上限（秒），不含音频发送耗时；同时用作建连超时",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="本地自签名 TLS 时跳过证书校验；仅限 127.0.0.1",
    )
    parser.add_argument(
        "--realtime",
        action="store_true",
        help="按 60 ms 实时节流发送；瞬时发送切不出句时使用",
    )
    args = parser.parse_args()

    try:
        pcm, rate = read_pcm(args.audio)
    except (OSError, wave.Error, ValueError) as exc:
        print(f"FAIL 探针音频不可用：{exc}", file=sys.stderr)
        return 2

    ssl_context = None
    if args.url.startswith("wss://"):
        ssl_context = ssl.create_default_context()
        if args.insecure:
            ssl_context.check_hostname = False
            ssl_context.verify_mode = ssl.CERT_NONE

    try:
        with connect(args.url, ssl=ssl_context, open_timeout=args.timeout, proxy=None) as socket:
            socket.send(
                json.dumps(
                    {
                        "mode": "2pass",
                        "chunk_size": [5, 10, 5],
                        "chunk_interval": 10,
                        "audio_fs": 16000,
                        "wav_format": "pcm",
                        "is_speaking": True,
                        "itn": True,
                    }
                )
            )
            chunk_bytes = max(1, rate * 2 * CHUNK_MS // 1000)
            started = time.perf_counter()
            for offset in range(0, len(pcm), chunk_bytes):
                socket.send(pcm[offset : offset + chunk_bytes])
                if args.realtime:
                    time.sleep(CHUNK_MS / 1000)
            socket.send(json.dumps({"is_speaking": False}))
            # 收尾帧之后才开始计时：--realtime 的发送耗时不再吃掉等待预算
            deadline = time.perf_counter() + args.timeout

            while (remaining := deadline - time.perf_counter()) > 0:
                try:
                    raw = socket.recv(timeout=remaining)
                except TimeoutError:
                    break
                message = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
                text = is_offline_final(json.loads(message))
                if text:
                    elapsed_ms = round((time.perf_counter() - started) * 1000)
                    print(f"PASS {elapsed_ms} ms text={text}")
                    return 0
    except InvalidURI as exc:
        print(f"FAIL 地址不合法：{exc}（应形如 wss://127.0.0.1:10096）", file=sys.stderr)
        return 2
    except (OSError, TimeoutError) as exc:
        print(f"FAIL 连接或读取失败：{exc}", file=sys.stderr)
        return 1
    except ConnectionClosed as exc:
        # 服务端正常关闭或协议错误都可能走到这里；必须给 FAIL 而不是 Traceback。
        print(f"FAIL 连接被服务端关闭：{exc}", file=sys.stderr)
        return 1
    except WebSocketException as exc:
        # InvalidStatus / InvalidMessage：端口上不是 WS 服务，或 WS 路径不对
        print(f"FAIL 握手失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    except json.JSONDecodeError:
        print("FAIL 服务返回非 JSON 消息", file=sys.stderr)
        return 1

    print(f"FAIL {args.timeout} 秒内未收到 2pass-offline 非空文本", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
