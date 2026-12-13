"""companion 侧被顶替（4001）语义：专用码关平板、与网络断开（1011）区分。

8765 顶号用 close(4001, "replaced")；companion 必须识别它并以同码关平板，
让前端停止自动重连，避免两个 companion 进程互顶乒乓。
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from typing import Any

import pytest
from websockets.sync.server import serve

from companion.voice.runtime import SpeechConfig, SpeechRuntime


class _FakeClient:
    """记录 close code 的假平板连接。"""

    def __init__(self) -> None:
        self.closed_code: int | None = None

    async def send_text(self, raw: str) -> None:
        pass

    async def close(self, code: int = 1000) -> None:
        self.closed_code = code


@pytest.fixture
def closing_server() -> Iterator[tuple[int, list[int]]]:
    """login_ok 后等客户端发 go，再按预设 code 关闭；code 由测试逐次追加。"""
    codes: list[int] = []

    def handler(socket: Any) -> None:
        for raw in socket:
            msg = json.loads(raw)
            if msg.get("type") == "login":
                socket.send(json.dumps({"type": "login_ok"}))
            elif msg.get("type") == "go":
                code = codes.pop(0) if codes else 1011
                if code == 4001:
                    socket.send(json.dumps({"type": "error", "reason": "replaced"}))
                socket.close(code=code, reason="replaced" if code == 4001 else "")
                return

    server = serve(handler, "127.0.0.1", 0)
    port = server.socket.getsockname()[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield port, codes
    server.shutdown()


async def _run_until_closed(port: int) -> _FakeClient:
    runtime = SpeechRuntime(
        SpeechConfig(signaling_url=f"ws://127.0.0.1:{port}", internal_token="test")
    )
    channel = await runtime._ensure_channel("pad_01", 1)
    client = _FakeClient()
    channel.client = client  # type: ignore[assignment]  # 测试用 fake 替代真实 WebSocket
    # 客户端就位后再让服务端关闭，保证 close 分支能观察到 client
    await channel.ws.send(json.dumps({"type": "go"}))
    assert channel.reader is not None
    await asyncio.wait_for(channel.reader, timeout=5)
    await runtime.aclose()
    return client


@pytest.mark.asyncio
async def test_replaced_close_propagates_4001(closing_server: tuple[int, list[int]]) -> None:
    port, codes = closing_server
    codes.append(4001)
    client = await _run_until_closed(port)
    assert client.closed_code == 4001


@pytest.mark.asyncio
async def test_network_close_still_1011(closing_server: tuple[int, list[int]]) -> None:
    port, codes = closing_server
    codes.append(1011)
    client = await _run_until_closed(port)
    assert client.closed_code == 1011
