"""本地语音信令桩（开发专用，禁止部署）。

用于在没有真实 ASR/TTS 的情况下，验证 companion 的 /rtc/* 与 /ws/signaling 链路。
不 import 课堂代码、不读取 D:\\2605、不依赖任何外部服务。

帧格式与 src/companion/voice/runtime.py 严格对齐：

    <- {"type": "login", "device_code": "<uid>"}          runtime → 桩
    -> {"type": "login_ok"}                                桩 → runtime（3 秒内）
    <- {"type": "invite", "from": uid, "to": agent}        runtime → 桩
    <- {"type": "offer", ... "sdp": "..."}                 runtime → 桩
    -> {"type": "answer", "sdp": "..."}                    桩 → runtime（8 秒内）
    <- {"type": "candidate", ...}                          runtime → 桩（回显）
    <- {"type": "hangup", ...}                             runtime → 桩（忽略）
    -> {"type": "call_text", "kind": "asr_partial", ...}   桩 → runtime（延迟 200ms）
    -> {"type": "call_text", "kind": "asr_final", ...}     桩 → runtime（再 200ms）
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging

from websockets.asyncio.server import ServerConnection, serve

LOG = logging.getLogger("speech-stub")

# 桩返回的占位 SDP：只要求是合法字符串，本项目当前不接真实媒体
FAKE_ANSWER_SDP = "v=0\r\no=- 0 0 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"

PARTIAL_TEXT = "我想听越"
FINAL_TEXT = "我想听越剧。"


async def _emit_transcripts(ws: ServerConnection) -> None:
    """offer 之后按 200ms 间隔下发 partial/final，验证 turn_id 归一。"""
    await asyncio.sleep(0.2)
    for kind, text in (("asr_partial", PARTIAL_TEXT), ("asr_final", FINAL_TEXT)):
        try:
            await ws.send(
                json.dumps({"type": "call_text", "kind": kind, "text": text}, ensure_ascii=False)
            )
        except Exception:  # 连接已断，停止下发
            return
        await asyncio.sleep(0.2)


async def handle(ws: ServerConnection) -> None:
    peer = ws.remote_address
    LOG.info("客户端接入：%s", peer)
    tasks: set[asyncio.Task[None]] = set()
    try:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except ValueError:
                LOG.warning("非 JSON 帧，忽略")
                continue
            kind = msg.get("type")
            if kind == "login":
                LOG.info("login device_code=%s", msg.get("device_code"))
                await ws.send(json.dumps({"type": "login_ok"}))
            elif kind == "invite":
                LOG.info("invite → 忽略（等 offer）")
            elif kind == "offer":
                LOG.info("offer：回 answer")
                await ws.send(json.dumps({"type": "answer", "sdp": FAKE_ANSWER_SDP}))
                task = asyncio.create_task(_emit_transcripts(ws))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
            elif kind == "candidate":
                LOG.info("candidate：回显")
                payload = {"type": "candidate"}
                for key in ("from", "to", "candidate"):
                    if key in msg:
                        payload[key] = msg[key]
                await ws.send(json.dumps(payload, ensure_ascii=False))
            elif kind == "hangup":
                LOG.info("hangup：忽略")
            else:
                LOG.debug("未处理帧：%s", kind)
    except Exception as exc:  # 连接异常断开
        LOG.info("连接结束：%s", exc)
    finally:
        for task in tasks:
            task.cancel()
        LOG.info("客户端断开：%s", peer)


async def main() -> None:
    parser = argparse.ArgumentParser(description="本地语音信令桩（开发专用）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    async with serve(handle, args.host, args.port):
        LOG.info("语音桩已启动：ws://%s:%d（禁止部署）", args.host, args.port)
        await asyncio.Future()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
