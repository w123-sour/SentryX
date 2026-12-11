"""8765 信令连接生命周期：同 device_code 重登顶掉旧连接、hangup/断连必收会话。

对应成员 1 的两个核对点（2026-12-11）：
1. hangup 帧（或 companion 直接断连）必须真正关掉 PeerConnection 与 ASR 桥接；
2. 同一 device_code 重新 login 时旧连接必须被顶掉，不允许双连接并存。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "voice_signaling_service.py"


def _load_signaling() -> ModuleType:
    existing = sys.modules.get("voice_signaling_service")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("voice_signaling_service", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["voice_signaling_service"] = module
    spec.loader.exec_module(module)
    return module


class _FakeWs:
    """可喂帧的假连接：close 记录调用；默认 close 即结束迭代（模拟真 WS 断开）。"""

    def __init__(self, messages: list[dict[str, Any]], end_on_close: bool = True) -> None:
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        for msg in messages:
            self._queue.put_nowait(json.dumps(msg))
        self.sent: list[dict[str, Any]] = []
        self.close_calls: list[tuple[int, str]] = []
        self._end_on_close = end_on_close

    def feed(self, msg: dict[str, Any]) -> None:
        self._queue.put_nowait(json.dumps(msg))

    def end(self) -> None:
        self._queue.put_nowait(None)

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.close_calls.append((code, reason))
        if self._end_on_close:
            self.end()

    def __aiter__(self) -> _FakeWs:
        return self

    async def __anext__(self) -> str:
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return item


class _FakeAsr:
    def __init__(self) -> None:
        self.close_count = 0

    async def close(self) -> None:
        self.close_count += 1


class _FakePc:
    def __init__(self) -> None:
        self.close_count = 0

    async def close(self) -> None:
        self.close_count += 1


def _service() -> Any:
    module = _load_signaling()
    return module.SignalingService("ws://127.0.0.1:10096", True, "", set())


def _fake_session(module: ModuleType, device_code: str = "pad_01") -> Any:
    return module.Session(device_code=device_code, pc=_FakePc(), asr=_FakeAsr())


async def _wait_for(predicate: Any, timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


def _login(code: str) -> dict[str, Any]:
    return {"type": "login", "device_code": code}


async def test_relogin_replaces_old_connection() -> None:
    """同 code 重登：旧连接收 replaced 并被关，注册表只留新连接。"""
    service = _service()
    ws_old = _FakeWs([_login("pad_01")])
    task_old = asyncio.create_task(service.handle(ws_old))
    await _wait_for(lambda: {"type": "login_ok"} in ws_old.sent)

    ws_new = _FakeWs([_login("pad_01")])
    task_new = asyncio.create_task(service.handle(ws_new))
    await _wait_for(lambda: {"type": "login_ok"} in ws_new.sent)

    assert {"type": "error", "reason": "replaced"} in ws_old.sent
    assert (4001, "replaced") in ws_old.close_calls
    await task_old  # 旧 handler 必须已收尾（finally 清完）
    assert service._connections["pad_01"].ws is ws_new

    ws_new.end()
    await task_new
    assert "pad_01" not in service._connections


async def test_relogin_waits_for_old_cleanup_before_login_ok() -> None:
    """旧 handler 没清完之前，新连接不能拿到 login_ok（防双 session 并存窗口）。"""
    service = _service()
    ws_old = _FakeWs([_login("pad_01")], end_on_close=False)
    task_old = asyncio.create_task(service.handle(ws_old))
    await _wait_for(lambda: {"type": "login_ok"} in ws_old.sent)

    ws_new = _FakeWs([_login("pad_01")])
    task_new = asyncio.create_task(service.handle(ws_new))
    await _wait_for(lambda: bool(ws_old.close_calls))
    await asyncio.sleep(0.05)
    assert {"type": "login_ok"} not in ws_new.sent  # 旧连接还活着，新登录在等

    ws_old.end()
    await task_old
    await _wait_for(lambda: {"type": "login_ok"} in ws_new.sent)
    ws_new.end()
    await task_new


async def test_concurrent_logins_are_serialized() -> None:
    """两条同 code 连接同时 login：持锁按序顶替，后到者不能越过先到者去顶它。"""
    service = _service()
    ws_old = _FakeWs([_login("pad_01")], end_on_close=False)
    task_old = asyncio.create_task(service.handle(ws_old))
    await _wait_for(lambda: {"type": "login_ok"} in ws_old.sent)

    # A 先 login：进入顶替流程，卡在等旧连接清理（锁被 A 持有）
    ws_a = _FakeWs([])
    task_a = asyncio.create_task(service.handle(ws_a))
    ws_a.feed(_login("pad_01"))
    await _wait_for(lambda: bool(ws_old.close_calls))

    # B 同时 login：必须排队，不能抢先把 A 顶掉
    ws_b = _FakeWs([])
    task_b = asyncio.create_task(service.handle(ws_b))
    ws_b.feed(_login("pad_01"))
    await asyncio.sleep(0.05)
    assert ws_a.close_calls == []  # A 还没拿到 login_ok，B 不能动它
    assert {"type": "login_ok"} not in ws_b.sent

    # 旧连接清理完 → A 完成登记 → 锁释放 → B 按序顶掉 A
    ws_old.end()
    await task_old
    await _wait_for(lambda: {"type": "login_ok"} in ws_b.sent)
    assert {"type": "login_ok"} in ws_a.sent  # A 确实先完成过登录
    assert (4001, "replaced") in ws_a.close_calls
    await task_a
    assert service._connections["pad_01"].ws is ws_b

    ws_b.end()
    await task_b
    assert service._connections == {}


async def test_different_devices_coexist() -> None:
    """不同 code 互不影响：都登记、都不被顶。"""
    service = _service()
    ws_a = _FakeWs([_login("pad_01")])
    ws_b = _FakeWs([_login("pad_02")])
    task_a = asyncio.create_task(service.handle(ws_a))
    task_b = asyncio.create_task(service.handle(ws_b))
    await _wait_for(lambda: {"type": "login_ok"} in ws_a.sent and {"type": "login_ok"} in ws_b.sent)

    assert ws_a.close_calls == [] and ws_b.close_calls == []
    assert service._connections["pad_01"].ws is ws_a
    assert service._connections["pad_02"].ws is ws_b

    ws_a.end()
    ws_b.end()
    await asyncio.gather(task_a, task_b)
    assert service._connections == {}


async def test_repeat_login_on_same_connection_is_idempotent() -> None:
    """同一条连接重复 login 不自我顶替。"""
    service = _service()
    ws = _FakeWs([_login("pad_01"), _login("pad_01")])
    task = asyncio.create_task(service.handle(ws))
    await _wait_for(lambda: ws.sent.count({"type": "login_ok"}) == 2)

    assert ws.close_calls == []
    assert service._connections["pad_01"].ws is ws
    ws.end()
    await task


async def test_hangup_closes_session_and_unregisters() -> None:
    """成员 1 核对点 ①：hangup → break → finally 全量清理（ASR + pc）。"""
    module = _load_signaling()
    service = _service()
    session = _fake_session(module)

    async def fake_build(*args: Any, **kwargs: Any) -> Any:
        return session

    service._build_session = fake_build
    ws = _FakeWs([_login("pad_01"), {"type": "offer", "sdp": "x"}, {"type": "hangup"}])
    await service.handle(ws)

    assert session.closed is True
    assert session.asr.close_count == 1
    assert session.pc.close_count == 1
    assert "pad_01" not in service._connections


async def test_disconnect_without_hangup_still_closes_session() -> None:
    """companion 发完 hangup 就断连、帧丢了也一样：ConnectionClosed 走同一 finally。"""
    module = _load_signaling()
    service = _service()
    session = _fake_session(module)

    async def fake_build(*args: Any, **kwargs: Any) -> Any:
        return session

    service._build_session = fake_build

    class _DroppingWs(_FakeWs):
        async def __anext__(self) -> str:
            item = await self._queue.get()
            if item is None:
                raise module.ConnectionClosed(None, None)
            return item

    ws = _DroppingWs([_login("pad_01"), {"type": "offer", "sdp": "x"}])
    ws.end()
    await service.handle(ws)

    assert session.closed is True
    assert session.asr.close_count == 1
    assert session.pc.close_count == 1
    assert "pad_01" not in service._connections


async def test_session_close_is_idempotent() -> None:
    """ICE failed 主动回收与 finally 兜底会各调一次 close，不允许重复关。"""
    module = _load_signaling()
    session = _fake_session(module)
    await session.close()
    await session.close()
    assert session.asr.close_count == 1
    assert session.pc.close_count == 1
