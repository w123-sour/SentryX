"""Day05 T1/T3① 回归：HTTPS Origin 白名单 + E13 撤销关闭重试队列。

不依赖 Docker 与课堂工程：用 FakeWS 驱动 SpeechRuntime 的关闭路径。
"""

from __future__ import annotations

import asyncio
from typing import Any, cast

from companion.config import Settings
from companion.contracts.ports import AuthContext
from companion.platform.api import BindingIn
from companion.platform.port import PlatformPort
from companion.platform.store import PlatformStore
from companion.voice import runtime as runtime_mod
from companion.voice.runtime import DeviceChannel, SpeechConfig, SpeechRuntime


class FakeWS:
    """最小上游 WebSocket：记录 send/close 次数，可配置 close 失败次数。"""

    def __init__(self, close_failures: int = 0) -> None:
        self.sent: list[str] = []
        self.close_calls = 0
        self.close_failures = close_failures
        self.closed = False

    async def send(self, text: str) -> None:
        self.sent.append(text)

    async def close(self) -> None:
        self.close_calls += 1
        if self.close_calls <= self.close_failures:
            raise ConnectionError(f"close failed #{self.close_calls}")
        self.closed = True

    def __aiter__(self) -> Any:
        async def _empty() -> Any:
            if False:
                yield ""  # pragma: no cover

        return _empty()


def _channel(ws: FakeWS, device_id: str = "pad_1") -> DeviceChannel:
    return DeviceChannel(
        device_id=device_id,
        uid="u_1",
        binding_version=1,
        session_id="sess_1",
        ws=ws,
    )


def _runtime() -> SpeechRuntime:
    return SpeechRuntime(SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test"))


# ---------- T1：HTTPS Origin 与 TLS 配置 ----------


def test_default_origins_include_https_loopback() -> None:
    """本地 HTTPS 回环源必须在默认白名单内，否则 wss 握手被 1008 拒。

    绕过 .env：本地 .env 仍是旧的 http-only 值，会盖掉代码默认值。
    """
    settings = Settings(_env_file=None)
    origins = settings.signaling_origins.split(",")
    assert "http://127.0.0.1:8000" in origins
    assert "https://127.0.0.1:8000" in origins


def test_env_example_enables_https_paths() -> None:
    """.env.example 必须给出 https 源和 TLS 字段，新环境才能开箱配 HTTPS。"""
    from pathlib import Path

    example = (Path(__file__).resolve().parents[3] / ".env.example").read_text(encoding="utf-8")
    assert "https://127.0.0.1:8000" in example
    assert "TLS_CERTFILE=" in example
    assert "TLS_KEYFILE=" in example


def test_tls_config_defaults_empty_for_http_compat() -> None:
    """未配置证书时两字段为空，run() 退回 HTTP，不破坏明文开发。"""
    settings = Settings(_env_file=None)
    assert settings.tls_certfile == ""
    assert settings.tls_keyfile == ""


# ---------- T3①：E13 撤销关闭重试 ----------


async def test_close_device_detaches_channel_synchronously() -> None:
    """撤销回调返回时通道已从注册表移除，旧会话立即失效。"""
    runtime = _runtime()
    ws = FakeWS()
    channel = _channel(ws)
    runtime._channels[channel.device_id] = channel
    runtime._owners[channel.session_id] = channel.device_id

    await runtime.close_device(channel.device_id)

    assert channel.device_id not in runtime._channels
    assert channel.session_id not in runtime._owners
    assert channel.closed is True
    # 网络关闭转入后台任务，稍后应完成
    await asyncio.sleep(0)
    await runtime.aclose()


async def test_close_device_retries_then_succeeds() -> None:
    """网络关闭首次失败会重试，最终成功，且 hangup 先于关闭发出。"""
    runtime = _runtime()
    ws = FakeWS(close_failures=1)
    channel = _channel(ws)
    runtime._channels[channel.device_id] = channel

    await runtime.close_device(channel.device_id)
    # 退避 0.2s + 重试，留足时间
    await asyncio.sleep(0.6)

    assert ws.close_calls == 2
    assert ws.closed is True
    assert any("hangup" in msg for msg in ws.sent)
    await runtime.aclose()


async def test_close_device_exhausts_retries_without_raising() -> None:
    """重试耗尽后记 ERROR 日志、不抛异常到业务；aclose 正常收尾。"""
    runtime = _runtime()
    ws = FakeWS(close_failures=99)
    channel = _channel(ws)
    runtime._channels[channel.device_id] = channel

    # 缩短退避，让测试跑得快，且不改生产默认值
    original_base = runtime_mod._CLOSE_RETRY_BASE_S
    runtime_mod._CLOSE_RETRY_BASE_S = 0.01
    try:
        await runtime.close_device(channel.device_id)
        await asyncio.sleep(0.2)
        assert ws.close_calls == runtime_mod._CLOSE_RETRY_MAX
        assert channel.device_id not in runtime._channels
    finally:
        runtime_mod._CLOSE_RETRY_BASE_S = original_base
        await runtime.aclose()


async def test_close_device_no_channel_is_noop() -> None:
    """设备无在线通道时撤销是空操作（幂等）。"""
    runtime = _runtime()
    await runtime.close_device("pad_absent")
    assert runtime._close_retries == set()
    await runtime.aclose()


async def test_binding_succeeds_even_if_revoke_callback_raises() -> None:
    """T3① 兜底：撤销回调抛异常不得回滚已提交的绑定或让请求失败。"""
    store = PlatformStore()

    async def broken_revoked(device_id: str) -> None:
        raise RuntimeError("语音侧临时故障")

    port = PlatformPort(store, on_binding_revoked=broken_revoked)
    actor = AuthContext(actor_id="operator_1", role="operator", identity_mode="generic")
    body = BindingIn(room_id="room_b", bed_no=2, elder_id=None, expected_version=1)
    result = cast(
        dict[str, Any],
        await port.execute("bind_device", actor, {"device_id": "pad_demo_03", "body": body}),
    )
    assert result["device_id"] == "pad_demo_03"
    assert result["binding_version"] >= 1
