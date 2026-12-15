"""F4 回归：per-turn 并发合成不阻塞控制面；stale turn 取消丢弃；云端并发上限。

背景（2026-12-15 裁决）：接收循环曾 await 整段出网合成（实测拖住同连接
后续缓存句 19.5s，并拖住 stopped 回待机与 hangup）。修复后合成进 task，
新请求取消旧 task，stopped/断线统一取消；平板侧另有迟到音频丢弃双保险。
"""

import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "voice_signaling_service.py"


def _signaling() -> ModuleType:
    """独立加载语音进程模块（单跑本文件时 scripts 不在 sys.path）。"""
    existing = sys.modules.get("voice_signaling_service")
    if existing is not None:
        return existing
    spec = importlib.util.spec_from_file_location("voice_signaling_service", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["voice_signaling_service"] = module
    spec.loader.exec_module(module)
    return module


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


def _svc(tmp_path: Path) -> Any:
    return _signaling().SignalingService("", False, "", set(), tts_cache_dir=str(tmp_path))


@pytest.mark.asyncio
async def test_new_tts_not_blocked_by_slow_previous_and_stale_discarded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _svc(tmp_path)
    ws = _FakeWS()
    started = asyncio.Event()

    async def clip(text: str) -> bytes:
        if text.startswith("slow"):
            started.set()
            await asyncio.sleep(5)
        return b"mp3"

    monkeypatch.setattr(svc, "_tts_clip", clip)
    tasks: dict[str, asyncio.Task[None]] = {}
    svc._request_tts(ws, {"turn_id": "t1", "text": "slow sentence"}, tasks)
    await asyncio.wait_for(started.wait(), 1)
    svc._request_tts(ws, {"turn_id": "t2", "text": "fast sentence"}, tasks)
    await asyncio.sleep(0.05)
    pairs = [(m["type"], m.get("turn_id")) for m in ws.sent]
    assert ("tts_audio", "t2") in pairs  # 后句立即发，不被前句合成阻塞
    assert ("tts_audio", "t1") not in pairs  # stale turn 取消丢弃
    assert not tasks


@pytest.mark.asyncio
async def test_stopped_cancels_inflight_synthesis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _svc(tmp_path)
    ws = _FakeWS()
    started = asyncio.Event()

    async def clip(text: str) -> bytes:
        started.set()
        await asyncio.sleep(5)
        return b"mp3"

    monkeypatch.setattr(svc, "_tts_clip", clip)
    tasks: dict[str, asyncio.Task[None]] = {}
    svc._request_tts(ws, {"turn_id": "t1", "text": "slow"}, tasks)
    await asyncio.wait_for(started.wait(), 1)
    svc._cancel_tts(tasks)  # stopped / hangup / 断线路径
    await asyncio.sleep(0.05)
    assert ws.sent == []
    assert not tasks


@pytest.mark.asyncio
async def test_cloud_synthesis_concurrency_capped_and_cache_skips_cloud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    svc = _svc(tmp_path)
    ws = _FakeWS()
    concurrent = 0
    peak = 0

    async def cloud(text: str, clip: Path) -> None:
        nonlocal concurrent, peak
        concurrent += 1
        peak = max(peak, concurrent)
        await asyncio.sleep(0.05)
        concurrent -= 1
        clip.write_bytes(b"mp3")

    monkeypatch.setattr(svc, "_tts_cloud", cloud)
    # 每条连接一份 task 表（同连接新请求会取消旧 task，并发上限跨连接生效）
    dicts: list[dict[str, asyncio.Task[None]]] = []
    for i in range(5):
        tasks: dict[str, asyncio.Task[None]] = {}
        dicts.append(tasks)
        svc._request_tts(ws, {"turn_id": f"t{i}", "text": f"sentence {i}"}, tasks)
        await asyncio.sleep(0)  # 让 task 起跑，模拟多设备连续请求
    await asyncio.gather(*(t for d in dicts for t in d.values()))
    assert peak <= 3
    assert sum(m["type"] == "tts_audio" for m in ws.sent) == 5
    # 缓存命中不再出网：同文本再请求不触发 cloud
    calls = 0

    async def counting_cloud(text: str, clip: Path) -> None:
        nonlocal calls
        calls += 1
        clip.write_bytes(b"mp3")

    monkeypatch.setattr(svc, "_tts_cloud", counting_cloud)
    again: dict[str, asyncio.Task[None]] = {}
    svc._request_tts(ws, {"turn_id": "again", "text": "sentence 0"}, again)
    await asyncio.gather(*list(again.values()))
    assert calls == 0
