"""声纹服务手工验收：注册 → 同/异音频 → 删除 → 再比对。"""

from __future__ import annotations

import argparse
import asyncio
import base64
import math

import httpx

from companion.voice.speaker import derive_voiceprint_ref


def _pcm(freq: int, seconds: int = 2) -> bytes:
    frames = bytearray()
    for index in range(16000 * seconds):
        value = int(8000 * math.sin(2 * math.pi * freq * index / 16000))
        frames += value.to_bytes(2, "little", signed=True)
    return bytes(frames)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


async def _run(host: str, port: int, token: str, secret: str) -> int:
    base = f"http://{host}:{port}"
    headers = {"Authorization": f"Bearer {token}"}
    ref = derive_voiceprint_ref(secret, "E_VERIFY")
    token_name = "cnd_" + "1" * 24
    async with httpx.AsyncClient(timeout=5.0) as client:
        print("health:", (await client.get(f"{base}/health")).json())
        enroll = await client.post(
            f"{base}/internal/speaker/enroll",
            json={"pcm_b64": _b64(_pcm(440)), "voiceprint_ref": ref},
            headers=headers,
        )
        print("enroll:", enroll.json())
        same = await client.post(
            f"{base}/internal/speaker/match",
            json={
                "pcm_b64": _b64(_pcm(440)),
                "candidates": [{"token": token_name, "voiceprint_ref": ref}],
            },
            headers=headers,
        )
        print("same:", same.json())
        other = await client.post(
            f"{base}/internal/speaker/match",
            json={
                "pcm_b64": _b64(_pcm(880)),
                "candidates": [{"token": token_name, "voiceprint_ref": ref}],
            },
            headers=headers,
        )
        print("other:", other.json())
        await client.delete(f"{base}/internal/speaker/{ref}", headers=headers)
        after = await client.post(
            f"{base}/internal/speaker/match",
            json={
                "pcm_b64": _b64(_pcm(440)),
                "candidates": [{"token": token_name, "voiceprint_ref": ref}],
            },
            headers=headers,
        )
        print("after:", after.json())
    score = (same.json() or {}).get("similarity", 0.0)
    passed = score >= 0.99 and other.json() is None and after.json() is None
    print("RESULT:", "PASS" if passed else "FAIL")
    return 0 if passed else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="声纹服务手工验收")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--token", default="dev-token")
    parser.add_argument("--ref-secret", default="dev-secret")
    args = parser.parse_args()
    raise SystemExit(asyncio.run(_run(args.host, args.port, args.token, args.ref_secret)))


if __name__ == "__main__":
    main()
