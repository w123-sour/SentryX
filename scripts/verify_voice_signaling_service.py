"""自建信令服务直连验收：真实 WebRTC 音频 → FunASR → call_text。

uv run --frozen python scripts/voice_signaling_service.py --port 8765
uv run --frozen python scripts/verify_voice_signaling_service.py
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
from pathlib import Path

from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.contrib.media import MediaPlayer
from websockets.asyncio.client import connect

DEFAULT_WAV = Path(__file__).resolve().parent / "fixtures" / "probe_l3_zh_16k.wav"


async def wait_ice_complete(pc: RTCPeerConnection, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while pc.iceGatheringState != "complete":
        if asyncio.get_running_loop().time() > deadline:
            return
        await asyncio.sleep(0.05)


async def main() -> int:
    parser = argparse.ArgumentParser(description="自建信令服务直连验收")
    parser.add_argument("--url", default="ws://127.0.0.1:8765")
    parser.add_argument("--wav", type=Path, default=DEFAULT_WAV)
    parser.add_argument("--device", default="pad_demo_01")
    parser.add_argument("--timeout", type=float, default=20.0)
    args = parser.parse_args()

    player = MediaPlayer(str(args.wav))
    if player.audio is None:
        print("FAIL 无法从 WAV 读取音频轨")
        return 1

    pc = RTCPeerConnection()
    pc.addTrack(player.audio)
    offer = await pc.createOffer()
    await pc.setLocalDescription(offer)
    await wait_ice_complete(pc)
    local = pc.localDescription
    if local is None:
        print("FAIL 本地 SDP 为空")
        return 1

    queue: asyncio.Queue[dict] = asyncio.Queue()

    async def reader(ws) -> None:
        try:
            async for raw in ws:
                queue.put_nowait(json.loads(raw))
        except Exception:
            return

    finals: list[str] = []
    partials: list[str] = []
    try:
        async with connect(args.url, proxy=None) as ws:
            read_task = asyncio.create_task(reader(ws))
            await ws.send(json.dumps({"type": "login", "device_code": args.device}))
            login = await asyncio.wait_for(queue.get(), timeout=5)
            if login.get("type") != "login_ok":
                print(f"FAIL 登录失败：{login}")
                return 1
            await ws.send(json.dumps({"type": "invite", "from": args.device, "to": "agent001"}))
            await ws.send(json.dumps({"type": "offer", "from": args.device, "sdp": local.sdp}))
            print("[OK] 已发送 offer，等待 answer")

            deadline = asyncio.get_running_loop().time() + args.timeout
            answered = False
            while asyncio.get_running_loop().time() < deadline:
                msg = await asyncio.wait_for(queue.get(), timeout=args.timeout)
                kind = msg.get("type")
                if kind == "answer":
                    await pc.setRemoteDescription(
                        RTCSessionDescription(sdp=str(msg.get("sdp") or ""), type="answer")
                    )
                    answered = True
                    print("[OK] 收到 answer，开始发送音频")
                elif kind == "candidate" and answered:
                    # 直连时 answer 已带候选；这里仅记录，不重复添加
                    continue
                elif kind == "call_text":
                    text = str(msg.get("text") or "")
                    if msg.get("kind") == "asr_partial":
                        partials.append(text)
                    elif msg.get("kind") == "asr_final":
                        finals.append(text)
                        print(f"[OK] final：{text}")
                        if "欢迎" in text:
                            break
                elif kind == "error":
                    print(f"[WARN] 服务端错误：{msg}")
            read_task.cancel()
    finally:
        with contextlib.suppress(Exception):
            player.audio.stop()
        await pc.close()

    print(f"partial={partials}")
    if any("欢迎" in text for text in finals):
        print("\nPASS 真实 WebRTC 音频已转为文本。")
        return 0
    print("\nFAIL 未收到包含“欢迎”的 final 文本。")
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
