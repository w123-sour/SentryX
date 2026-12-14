"""companion 启动前自动拉起 8765 信令的回归测试。

根治"用户在 IDE 里直接跑 companion、不走 dev.ps1 → 8765 无人拉起 →
/rtc/offer 持续 503 → 前端无限『语音断开了，2 秒后自动重连』"。
所有用例都 mock 掉真实进程/端口，不起服务。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from companion.config import Settings
from companion.main import _ensure_signaling_service, _signaling_launch_args


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "speech_internal_token": "test-token",
        "speech_signaling_url": "wss://127.0.0.1:8765/ws",
        "tls_certfile": "",
        "tls_keyfile": "",
        "voiceprint_internal_token": "",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def test_launch_args_align_with_dev_ps1(tmp_path: Path, monkeypatch: Any) -> None:
    """参数与 dev.ps1 段②一致：token/funasr/证书/声纹一个都不能少。"""
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    cert.write_text("cert", encoding="utf-8")
    key.write_text("key", encoding="utf-8")
    monkeypatch.setenv("FUNASR_PORT", "10096")
    settings = _settings(
        tls_certfile=str(cert),
        tls_keyfile=str(key),
        voiceprint_internal_token="vp-token",
    )

    args = _signaling_launch_args(settings, "127.0.0.1", 8765, tmp_path)

    assert str(tmp_path / "scripts" / "voice_signaling_service.py") in args
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert args[args.index("--port") + 1] == "8765"
    assert args[args.index("--funasr-url") + 1] == "wss://127.0.0.1:10096"
    assert "--funasr-insecure" in args
    assert args[args.index("--token") + 1] == "test-token"
    assert args[args.index("--certfile") + 1] == str(cert)
    assert args[args.index("--keyfile") + 1] == str(key)
    assert args[args.index("--voiceprint-token") + 1] == "vp-token"


def test_skip_when_voice_disabled(monkeypatch: Any) -> None:
    """无 internal token = 语音显式关闭，不托管、不拉起。"""
    called: list[object] = []

    def fake_popen(*args: object, **kwargs: object) -> None:
        called.append(args)

    monkeypatch.setattr("companion.main.subprocess.Popen", fake_popen)
    out = _ensure_signaling_service(_settings(speech_internal_token=""))

    assert out is None
    assert called == []


def test_skip_when_signaling_is_remote(monkeypatch: Any) -> None:
    """信令指向远端时不拉起（本机进程管不了远端服务）。"""
    called: list[object] = []

    def fake_popen(*args: object, **kwargs: object) -> None:
        called.append(args)

    monkeypatch.setattr("companion.main.subprocess.Popen", fake_popen)
    out = _ensure_signaling_service(
        _settings(speech_signaling_url="wss://voice.internal.example:8765/ws")
    )

    assert out is not None and "远端地址" in out
    assert called == []


def test_reuse_when_port_already_listening(monkeypatch: Any) -> None:
    """端口已有服务（dev.ps1 已拉起 / reload 重入）→ 复用，不重复拉。"""
    monkeypatch.setattr("companion.main._signaling_port_open", lambda *_a, **_k: True)
    called: list[object] = []

    def fake_popen(*args: object, **kwargs: object) -> None:
        called.append(args)

    monkeypatch.setattr("companion.main.subprocess.Popen", fake_popen)
    out = _ensure_signaling_service(_settings())

    assert out is not None and "复用" in out
    assert called == []


def test_spawn_when_port_idle(monkeypatch: Any, tmp_path: Path) -> None:
    """端口空闲 → 按同款参数拉起，日志追加落盘，轮询到就绪后返回。"""
    checks = iter([False, True])
    monkeypatch.setattr("companion.main._signaling_port_open", lambda *_a, **_k: next(checks))
    # 让项目根指向 tmp_path，日志落到临时目录，不污染仓库
    monkeypatch.setattr("companion.main._project_root", lambda: tmp_path)

    launched: list[list[str]] = []

    class _FakePopen:
        def __init__(self, args: list[str], **_kwargs: object) -> None:
            launched.append(args)

    monkeypatch.setattr("companion.main.subprocess.Popen", _FakePopen)
    out = _ensure_signaling_service(_settings())

    assert out is not None and "已自动拉起" in out
    assert len(launched) == 1
    assert launched[0][launched[0].index("--token") + 1] == "test-token"
    assert (tmp_path / "logs" / "voice_signaling.log").parent.is_dir()
