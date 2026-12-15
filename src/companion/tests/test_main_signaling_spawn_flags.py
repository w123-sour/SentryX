"""回归：8765 看门狗自启的控制台 flag 不得弹窗（成员4 黑窗循环事故）。

事故链：DETACHED_PROCESS 使父进程无控制台 → venv python.exe 跳转启动器
再拉真解释器时 Windows 新开可见控制台 → 用户关窗即杀 8765 → 看门狗再拉再弹。
CREATE_NO_WINDOW 建不可见控制台且子进程继承，全程无弹窗。
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest

from companion import main as app_main
from companion.config import Settings


def test_win32_spawn_uses_no_window_not_detached(monkeypatch: pytest.MonkeyPatch) -> None:
    if sys.platform != "win32":
        pytest.skip("控制台 flag 语义仅 win32 适用")
    captured: dict[str, Any] = {}

    class _FakePopen:
        def __init__(self, args: list[str], **kw: Any) -> None:
            captured["args"] = args
            captured.update(kw)

    calls = {"n": 0}

    def _port_open(host: str, port: int) -> bool:
        # 首探（是否复用）报空闲，拉起后的就绪探针报就绪，避免真等 30s
        calls["n"] += 1
        return calls["n"] > 1

    monkeypatch.setattr(app_main.subprocess, "Popen", _FakePopen)
    monkeypatch.setattr(app_main, "_signaling_port_open", _port_open)
    settings = Settings(
        _env_file=None,
        speech_internal_token="t",
        speech_signaling_url="wss://127.0.0.1:8765",
    )
    line = app_main._ensure_signaling_service(settings)
    assert line is not None and "已自动拉起" in line
    flags = int(captured["creationflags"])
    assert flags & subprocess.CREATE_NO_WINDOW, "必须建不可见控制台，子进程继承不弹窗"
    assert not flags & subprocess.DETACHED_PROCESS, "DETACHED 会诱发跳转层新开可见控制台"


def test_spawn_skipped_without_speech_token() -> None:
    settings = Settings(_env_file=None, speech_internal_token="")
    assert app_main._ensure_signaling_service(settings) is None
