"""离线注册声纹：派生稳定 ref → 调 8766 → 可选写同意 JSONL。

用法：
    python scripts/enroll_voiceprint.py --elder-id E001 --staff-id S01 \
        --wav sample.wav --consent-log var/evidence/voiceprint_consent.jsonl
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import wave
from datetime import UTC, datetime
from pathlib import Path

import httpx

from companion.voice.speaker import derive_voiceprint_ref

MIN_BYTES = 48000


def _read_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as handle:
        if handle.getnchannels() != 1 or handle.getsampwidth() != 2:
            raise SystemExit("只接受 16 kHz 单声道 16 bit WAV")
        if handle.getframerate() != 16000:
            raise SystemExit("只接受 16 kHz 采样率")
        return handle.readframes(handle.getnframes())


def _read_pcm(path: Path) -> bytes:
    return path.read_bytes()


def _validate(pcm: bytes) -> bytes:
    if len(pcm) % 2 or len(pcm) < MIN_BYTES:
        raise SystemExit("PCM 必须是 16 bit 对齐且不少于 1.5 秒")
    return pcm


def main() -> None:
    parser = argparse.ArgumentParser(description="离线注册声纹")
    parser.add_argument("--elder-id", required=True)
    parser.add_argument("--wav", default="")
    parser.add_argument("--pcm", default="")
    parser.add_argument("--staff-id", default="")
    parser.add_argument("--consent-log", default="")
    parser.add_argument("--base-url", default="http://127.0.0.1:8766")
    parser.add_argument("--token", default=os.getenv("VOICEPRINT_INTERNAL_TOKEN", ""))
    parser.add_argument("--ref-secret", default=os.getenv("VOICEPRINT_REF_SECRET", ""))
    args = parser.parse_args()
    if bool(args.wav) == bool(args.pcm):
        raise SystemExit("--wav 与 --pcm 必须二选一")
    if not args.token or not args.ref_secret:
        raise SystemExit("缺少 VOICEPRINT_INTERNAL_TOKEN / VOICEPRINT_REF_SECRET")

    pcm = _validate(_read_wav(Path(args.wav)) if args.wav else _read_pcm(Path(args.pcm)))
    ref = derive_voiceprint_ref(args.ref_secret, args.elder_id)
    with httpx.Client(timeout=10.0) as client:
        response = client.post(
            f"{args.base_url.rstrip('/')}/internal/speaker/enroll",
            json={"pcm_b64": base64.b64encode(pcm).decode("ascii"), "voiceprint_ref": ref},
            headers={"Authorization": f"Bearer {args.token}"},
        )
    if response.status_code != 200:
        raise SystemExit(f"注册失败：{response.status_code} {response.text}")
    print("voiceprint_ref:", ref)
    print("model_version:", response.json().get("model_version"))
    if args.consent_log:
        if not args.staff_id:
            raise SystemExit("写同意记录必须提供 --staff-id")
        record = {
            "staff_id": args.staff_id,
            "elder_id": args.elder_id,
            "voiceprint_ref": ref,
            "occurred_at": datetime.now(UTC).isoformat(),
            "trace_id": f"trace_{os.urandom(6).hex()}",
        }
        path = Path(args.consent_log)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        print("consent:", path)


if __name__ == "__main__":
    main()
