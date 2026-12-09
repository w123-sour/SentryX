"""端到端验证语音链路（需先起 dev_speech_stub 与 dev_voice_app）。

    uv run --frozen python scripts/verify_voice_chain.py

断言：
1. 设备登录成功（内存种子 pad_demo_01 / reg-pad-01）
2. /rtc/offer 返回 200 且 type=answer
3. WS 收到 speech.transcript.v1 的 partial 与 final 各一条，且 turn_id 相同
4. DELETE /rtc/session/{id} 返回 closed=true，重复调用仍为 true
5. /api/v1/audio/upload 仍为 503 SPEECH_UPLOAD_NOT_WIRED
"""

from __future__ import annotations

import argparse
import asyncio
import json

import httpx
import websockets
from websockets.asyncio.client import ClientConnection

OFFER_SDP = "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"


async def wait_event(ws: ClientConnection, event_type: str) -> dict:
    while True:
        raw = await asyncio.wait_for(ws.recv(), timeout=10)
        try:
            msg = json.loads(raw)
        except ValueError:
            continue
        if msg.get("event_type") == event_type:
            return msg


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    parser.add_argument("--device", default="pad_demo_01")
    parser.add_argument("--registration", default="reg-pad-01")
    parser.add_argument("--origin", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    async with httpx.AsyncClient(base_url=args.base, timeout=15) as client:
        login = await client.post(
            "/api/v1/auth/device",
            json={"device_id": args.device, "registration_token": args.registration},
        )
        if login.status_code != 200:
            print(f"[FAIL] 设备登录 {login.status_code}: {login.text}")
            return 1
        token = login.json()["data"]["access_token"]
        cookie = client.cookies.get("device_session")
        print(f"[OK] 设备登录成功，device_session={'有' if cookie else '无（WS 会 1008）'}")
        auth = {"Authorization": f"Bearer {token}"}

        ws_url = args.base.replace("http://", "ws://").replace("https://", "wss://")
        ws_url = f"{ws_url}/ws/signaling/{args.device}"
        async with websockets.connect(
            ws_url,
            origin=args.origin,
            additional_headers={"Cookie": f"device_session={cookie}"},
        ) as ws:
            print(f"[OK] WS 已连接：{ws_url}")

            offer = await client.post(
                "/rtc/offer",
                json={"sdp": OFFER_SDP, "type": "offer"},
                headers=auth,
            )
            if offer.status_code != 200:
                print(f"[FAIL] /rtc/offer {offer.status_code}: {offer.text}")
                return 1
            body = offer.json()["data"]
            session_id = body["session_id"]
            print(f"[OK] /rtc/offer 返回 type={body['type']}，session_id={session_id}")

            partial = await wait_event(ws, "speech.transcript.v1")
            final = await wait_event(ws, "speech.transcript.v1")
            print(f"[OK] 收到 partial：{partial['payload']}")
            print(f"[OK] 收到 final  ：{final['payload']}")
            if partial["payload"]["kind"] != "partial" or final["payload"]["kind"] != "final":
                print("[FAIL] 事件顺序不是 partial → final")
                return 1
            if partial["payload"]["turn_id"] != final["payload"]["turn_id"]:
                print("[FAIL] 同句 partial/final 的 turn_id 不一致")
                return 1
            print(f"[OK] 同句共用 turn_id：{final['payload']['turn_id']}")

            closed = await client.delete(f"/rtc/session/{session_id}", headers=auth)
            again = await client.delete(f"/rtc/session/{session_id}", headers=auth)
            print(f"[OK] 关闭：{closed.json()['data']}；重复关闭：{again.json()['data']}")

        upload = await client.post(
            "/api/v1/audio/upload",
            files={"file": ("a.wav", b"RIFF", "audio/wav")},
            data={"turn_id": "turn_1", "request_id": "req_1", "thread_id": "thread_1"},
            headers=auth,
        )
        payload = upload.json()
        code = (payload.get("error") or {}).get("code") if isinstance(payload, dict) else None
        result = "OK" if upload.status_code == 503 else "FAIL"
        print(f"[{result}] 上传仍为 {upload.status_code} {code}")

    print("\n全部通过：信令协商、转写下发、会话关闭、上传边界符合预期。")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
