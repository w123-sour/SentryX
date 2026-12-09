"""PR2 装配回归：E13 换绑回调、语音能力关闭闸门、SpeechConfig 字段映射。

不依赖 Docker 与课堂工程：E13 用内存平台仓储，关闭闸门只断言 create_app 装配形状。
"""

from __future__ import annotations

from typing import Any, cast

from companion.config import Settings
from companion.contracts.ports import AuthContext
from companion.main import create_app
from companion.platform.api import BindingIn
from companion.platform.port import PlatformPort
from companion.platform.store import PlatformStore
from companion.voice.runtime import SpeechConfig


def _operator() -> AuthContext:
    return AuthContext(actor_id="operator_demo_a", role="operator", identity_mode="generic")


async def test_bind_device_fires_binding_revoked_callback() -> None:
    """E13：首次绑定即触发回调，把 device_id 交给语音侧立即关通道。"""
    store = PlatformStore()
    revoked: list[str] = []

    async def on_revoked(device_id: str) -> None:
        revoked.append(device_id)

    port = PlatformPort(store, on_binding_revoked=on_revoked)
    body = BindingIn(room_id="room_b", bed_no=2, elder_id=None, expected_version=1)
    result = cast(
        dict[str, Any],
        await port.execute(
            "bind_device", _operator(), {"device_id": "pad_demo_03", "body": body}
        ),
    )
    assert revoked == ["pad_demo_03"]
    assert result["device_id"] == "pad_demo_03"
    assert result["binding_version"] == 1


async def test_rebind_bumps_version_and_fires_callback() -> None:
    """E13：换绑递增 binding_version，旧通道立即关闭（不等下次 offer 懒关闭）。"""
    store = PlatformStore()
    revoked: list[str] = []

    async def on_revoked(device_id: str) -> None:
        revoked.append(device_id)

    port = PlatformPort(store, on_binding_revoked=on_revoked)
    body = BindingIn(room_id="room_b", bed_no=2, elder_id=None, expected_version=1)
    result = cast(
        dict[str, Any],
        await port.execute(
            "bind_device", _operator(), {"device_id": "pad_demo_01", "body": body}
        ),
    )
    assert result["binding_version"] == 2
    assert revoked == ["pad_demo_01"]


async def test_bind_device_without_callback_still_binds() -> None:
    """未注入回调（语音关闭）时绑定照常成功，不抛异常。"""
    store = PlatformStore()
    port = PlatformPort(store)
    body = BindingIn(room_id="room_b", bed_no=2, elder_id=None, expected_version=1)
    result = cast(
        dict[str, Any],
        await port.execute(
            "bind_device", _operator(), {"device_id": "pad_demo_03", "body": body}
        ),
    )
    assert result["binding_version"] == 1


def test_voice_disabled_gate() -> None:
    """空 token 口径的装配形状：signaling_port=None、voice 端口不挂载。"""
    app = create_app()
    assert app.state.signaling_port is None
    assert "voice" not in app.state.domain_ports


def test_speech_config_from_settings_mapping() -> None:
    """from_settings：device_uids JSON 解析、毫秒→秒换算与字段透传。"""
    settings = Settings(
        speech_signaling_url="wss://127.0.0.1:8765/ws",
        speech_internal_token="tok",
        speech_agent_uid="agent001",
        speech_device_uids='{"pad_01":"web001"}',
        speech_tls_insecure=True,
        speech_connect_timeout_ms=3000,
        speech_request_timeout_ms=8000,
    )
    cfg = SpeechConfig.from_settings(settings)
    assert cfg.signaling_url == "wss://127.0.0.1:8765/ws"
    assert cfg.internal_token == "tok"
    assert cfg.agent_uid == "agent001"
    assert cfg.device_uids == {"pad_01": "web001"}
    assert cfg.connect_timeout_s == 3.0
    assert cfg.request_timeout_s == 8.0
