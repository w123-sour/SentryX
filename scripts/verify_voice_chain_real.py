"""真实语音链路验收（companion + 自建信令服务 + FunASR）。

前置：
    uv run --frozen python scripts/voice_signaling_service.py --port 8765
    SPEECH_INTERNAL_TOKEN=dev-token ... uvicorn companion.main:app

    uv run --frozen python scripts/verify_voice_chain_real.py
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
from pathlib import Path

import httpx
import websockets
from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.contrib.media import MediaPlayer
from websockets.asyncio.client import ClientConnection

DEFAULT_WAV = Path(__file__).resolve().parent / "fixtures" / "probe_l3_zh_16k.wav"


async def wait_ice_complete(pc: RTCPeerConnection, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while pc.iceGatheringState != "complete":
        if asyncio.get_running_loop().time() > deadline:
            return
        await asyncio.sleep(0.05)


async def collect_transcripts(
    ws: ClientConnection, pc: RTCPeerConnection, timeout: float
) -> tuple[str, list[str]]:
    partials: list[str] = []
    finals: list[str] = []
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        raw = await asyncio.wait_for(ws.recv(), timeout=timeout)
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "candidate":
            # companion 透传的上游候选；answer 已带候选，这里只消费不重复添加
            continue
        if msg.get("event_type") != "speech.transcript.v1":
            continue
        payload = msg.get("payload") or {}
        text = str(payload.get("text") or "")
        if payload.get("kind") == "partial":
            partials.append(text)
        elif payload.get("kind") == "final":
            finals.append(text)
            if "欢迎" in text:
                return text, partials
    return (finals[-1] if finals else ""), partials


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--device", default="pad_demo_01")
    parser.add_argument("--registration", default="reg-pad-01")
    parser.add_argument("--origin", default="http://127.0.0.1:8000")
    parser.add_argument("--wav", type=Path, default=DEFAULT_WAV)
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args()

    player = MediaPlayer(str(args.wav))
    if player.audio is None:
        print("FAIL 无法读取 WAV 音频轨")
        return 1
    pc = RTCPeerConnection()
    pc.addTrack(player.audio)
    await pc.setLocalDescription(await pc.createOffer())
    await wait_ice_complete(pc)
    local = pc.localDescription
    if local is None:
        print("FAIL 本地 SDP 为空")
        return 1

    async with httpx.AsyncClient(base_url=args.base, timeout=20) as client:
        login = await client.post(
            "/api/v1/auth/device",
            json={"device_id": args.device, "registration_token": args.registration},
        )
        if login.status_code != 200:
            print(f"[FAIL] 设备登录 {login.status_code}: {login.text}")
            return 1
        token = login.json()["data"]["access_token"]
        cookie = client.cookies.get("device_session")
        auth = {"Authorization": f"Bearer {token}"}
        print("[OK] 设备登录成功")

        ws_url = args.base.replace("http://", "ws://").replace("https://", "wss://")
        ws_url = f"{ws_url}/ws/signaling/{args.device}"
        try:
            async with websockets.connect(
                ws_url,
                origin=args.origin,
                additional_headers={"Cookie": f"device_session={cookie}"},
            ) as ws:
                print(f"[OK] WS 已连接：{ws_url}")
                offer = await client.post(
                    "/rtc/offer",
                    json={"sdp": local.sdp, "type": "offer"},
                    headers=auth,
                )
                if offer.status_code != 200:
                    print(f"[FAIL] /rtc/offer {offer.status_code}: {offer.text}")
                    return 1
                body = offer.json()["data"]
                session_id = body["session_id"]
                print(f"[OK] /rtc/offer 返回 type={body['type']}，session_id={session_id}")
                await pc.setRemoteDescription(
                    RTCSessionDescription(sdp=str(body["sdp"]), type="answer")
                )
                print("[OK] answer 已设置，开始发送真实音频")

                final, partials = await collect_transcripts(ws, pc, args.timeout)
                closed = await client.delete(f"/rtc/session/{session_id}", headers=auth)
                print(f"[OK] 关闭：{closed.json()['data']}")
        finally:
            with contextlib.suppress(Exception):
                player.audio.stop()
            await pc.close()

    print(f"partial={partials}")
    if "欢迎" in final:
        print("\nPASS companion → 自建信令 → FunASR 全链路真实转写通过。")
        return 0
    print("\nFAIL 未收到包含“欢迎”的 final 文本。")
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
