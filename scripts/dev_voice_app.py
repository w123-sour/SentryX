"""临时开发入口：不修改 main.py 完成 voice 域装配与信令配置。

用法（在仓库根执行）：
    uv run --frozen python scripts/dev_voice_app.py --port 8000

成员 1 的 PR2 合入后，本文件应删除或归档，改用正式装配。
"""

from __future__ import annotations

import argparse
import os
from typing import Any

import uvicorn

from companion.contracts.ports import AuthContext
from companion.main import app
from companion.voice.domain_port import VoiceDomainPort
from companion.voice.runtime import SpeechConfig, SpeechRuntime

DEFAULT_ORIGINS = ("http://127.0.0.1:8000", "http://localhost:8000")


class _SignalingAuthorizer:
    """开发入口放行 signaling，其余操作委托正式授权器。

    `PlatformAuthorizer.authorize` 未登记 signaling，会 fail-closed 返回 False，
    导致 WS 直接 1008。正式装配时应由成员 1 把 signaling 加进白名单。
    """

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        if operation == "signaling":
            return actor.role == "device" and arguments.get("device_id") == actor.device_id
        return await self._inner.authorize(actor, operation, arguments)


def build_runtime() -> SpeechRuntime:
    config = SpeechConfig(
        signaling_url=os.getenv("DEV_SIGNALING_URL", "ws://127.0.0.1:8765"),
        internal_token=os.getenv("DEV_SPEECH_TOKEN", "dev-token"),
        agent_uid=os.getenv("DEV_SPEECH_AGENT_UID", "agent001"),
        tls_insecure=True,
    )
    return SpeechRuntime(config)


def main() -> None:
    parser = argparse.ArgumentParser(description="开发启动入口（注入 voice 域）")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    runtime = build_runtime()
    # create_app 里 domain_ports 是可变 dict，这里注入即可生效
    app.state.domain_ports["voice"] = VoiceDomainPort(runtime)
    app.state.signaling_port = runtime
    if app.state.authorizer is not None:
        app.state.authorizer = _SignalingAuthorizer(app.state.authorizer)
    raw_origins = os.getenv("DEV_SIGNALING_ORIGINS", "")
    origins = tuple(item.strip() for item in raw_origins.split(",") if item.strip())
    app.state.signaling_origins = frozenset(origins or DEFAULT_ORIGINS)

    # 必须传 app 对象：传 "companion.main:app" 字符串会重新 import，注入丢失
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
