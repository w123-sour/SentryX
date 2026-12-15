"""aiortc PeerConnection 管理骨架：只搭媒体通道，不做 ASR/TTS 实现。

DEPRECATED —— 历史回归测试用，生产不挂载，勿新增业务（见 companion.rtc 包说明）。
"""

from __future__ import annotations

import logging
from typing import Any

from aiortc import RTCIceCandidate, RTCPeerConnection, RTCSessionDescription

logger = logging.getLogger(__name__)


class PeerManager:
    """按 session_id 管理 WebRTC 连接，连接断开时自动回收。"""

    def __init__(self) -> None:
        self._peers: dict[str, RTCPeerConnection] = {}

    async def create_answer(self, session_id: str, sdp: str) -> str:
        pc = self._peers.get(session_id)
        if pc is None:
            pc = RTCPeerConnection()
            self._peers[session_id] = pc

            @pc.on("datachannel")
            def on_datachannel(channel: Any) -> None:
                @channel.on("message")
                def on_message(message: Any) -> None:
                    # 骨架：回声通道，真实实现把消息转给 System One
                    channel.send(f"echo: {message}")

            @pc.on("connectionstatechange")
            async def on_state_change() -> None:
                if pc.connectionState in ("failed", "closed", "disconnected"):
                    await self.close(session_id)

            # session_id 是随机会话标识，非长者身份，符合日志脱敏约定
            logger.info("WebRTC 连接建立 session=%s", session_id)

        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="offer"))
        answer = await pc.createAnswer()
        await pc.setLocalDescription(answer)
        local = pc.localDescription
        if local is None:
            raise RuntimeError("setLocalDescription 之后 localDescription 不应为空")
        return local.sdp

    async def add_ice(self, session_id: str, candidate: RTCIceCandidate) -> None:
        pc = self._peers.get(session_id)
        if pc is None:
            raise KeyError(f"未知 session_id: {session_id}")
        # aiortc 只接受 RTCIceCandidate 对象，直接传 dict 会在内部取 .sdpMid 时 AttributeError
        await pc.addIceCandidate(candidate)

    async def close(self, session_id: str) -> None:
        pc = self._peers.pop(session_id, None)
        if pc is not None:
            await pc.close()
            logger.info("WebRTC 连接关闭 session=%s", session_id)
