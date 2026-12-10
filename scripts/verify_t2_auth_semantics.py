"""Day05 T2 实测：RTC/HTTP 与 WS 两条授权路径语义一致性 + 跨设备/过期会话拒绝证据。

不依赖 Docker / 课堂工程 / 真库：用可控 FakeAuth 驱动真实 create_app 的授权链，
HTTP 走真实 VoiceDomainPort + SpeechRuntime（会话归属校验），WS 走真实握手守卫。
运行：.venv/Scripts/python.exe scripts/verify_t2_auth_semantics.py
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from companion.contracts.ports import AuthContext, DeviceLoginIn, LoginIn, LoginOut
from companion.main import create_app
from companion.voice.domain_port import VoiceDomainPort
from companion.voice.runtime import SpeechConfig, SpeechRuntime

ORIGIN = "https://test"


class FakeAuth:
    """可控授权器：token→actor 映射可现场改，模拟换绑/过期。

    authorize 按真实语义实现：signaling 必须 device_id 等于 actor.device_id；
    rtc_* 要求 role=device；其余默认 fail-closed。
    """

    def __init__(self) -> None:
        self.tokens: dict[str, AuthContext] = {}
        self.revoked: set[str] = set()

    def add(self, token: str, device_id: str, binding_version: int = 1) -> None:
        self.tokens[token] = AuthContext(
            actor_id=device_id,
            role="device",
            device_id=device_id,
            room_id="room_a",
            binding_version=binding_version,
            identity_mode="generic",
        )

    async def authenticate(self, token: str) -> AuthContext | None:
        # 过期/换绑：token 被撤销后 authenticate 返回 None → HTTP 401 / WS 1008
        if token in self.revoked:
            return None
        return self.tokens.get(token)

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        if operation == "signaling":
            return actor.role == "device" and arguments.get("device_id") == actor.device_id
        if operation in {"rtc_offer", "rtc_ice", "rtc_close", "upload_audio"}:
            return actor.role == "device"
        return False

    async def login(self, payload: LoginIn) -> LoginOut | None:
        return None

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        return None


def make_client() -> tuple[TestClient, FakeAuth, SpeechRuntime]:
    auth = FakeAuth()
    runtime = SpeechRuntime(SpeechConfig(signaling_url="ws://127.0.0.1:1", internal_token="test"))
    app = create_app(
        authorizer=auth,
        domain_ports={"voice": VoiceDomainPort(runtime)},
        signaling_origins=(ORIGIN,),
    )
    return TestClient(app), auth, runtime


def hdr(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def main() -> None:
    results: list[tuple[str, str, int | str, bool]] = []

    def record(name: str, expect: str, got: int | str, ok: bool) -> None:
        results.append((name, expect, got, ok))
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: expect={expect} got={got}")

    # ── HTTP /rtc/*：资源锚点 = actor.device_id ──
    client, auth, runtime = make_client()
    auth.add("tokA", "pad_A")
    auth.add("tokB", "pad_B")

    # 注入 A 的真实会话归属（模拟 A 已 offer 成功注册），再让 B 跨设备操作。
    # 不直接走 offer 是因为它要等上游 WS answer；归属表 _owners 是 runtime 的真实状态。
    runtime._owners["sess_A"] = "pad_A"

    # B 带自己的 token 去关 A 的会话 → owner 是 pad_A ≠ pad_B → SESSION_FORBIDDEN 403
    r = client.delete("/rtc/session/sess_A", headers=hdr("tokB"))
    record("HTTP 跨设备 close 被拒", 403, r.status_code, r.status_code == 403)

    # B 用 ice 操作 A 的会话：B 无对应 channel → 404（会话不存在于 B 的路由表）
    r = client.post(
        "/rtc/ice",
        json={"session_id": "sess_A", "candidate": {"candidate": "x", "sdpMid": "0"}},
        headers=hdr("tokB"),
    )
    record("HTTP 跨设备 ice 被拒", 404, r.status_code, r.status_code == 404)

    # 无凭证
    r = client.delete("/rtc/session/sess_A")
    record("HTTP 无凭证 401", 401, r.status_code, r.status_code == 401)

    # 过期会话：token 被撤销 → authenticate None → 401
    auth.revoked.add("tokA")
    r = client.delete("/rtc/session/sess_A", headers=hdr("tokA"))
    record("HTTP 过期会话 401", 401, r.status_code, r.status_code == 401)

    # 非 device 角色：构造 role=family 的 token 验 expose 的角色白名单 403
    # （authorize 里 rtc_* 要 role=device，family 在 expose 阶段就被拦）
    auth.tokens["tokFamily"] = AuthContext(actor_id="f1", role="family", identity_mode="generic")
    r = client.delete("/rtc/session/sess_A", headers=hdr("tokFamily"))
    record("HTTP family 角色 403", 403, r.status_code, r.status_code == 403)

    # ── WS /ws/signaling/{device_id}：路径 device_id 双保险 ──
    client2, auth2, _ = make_client()
    auth2.add("tokA", "pad_A")

    # 恶意 Origin → 1008
    try:
        with client2.websocket_connect(
            "/ws/signaling/pad_A",
            headers={"origin": "https://evil", "cookie": "device_session=tokA"},
        ):
            got: int | str = "connected"
    except Exception as exc:  # WebSocketDisconnect
        got = getattr(exc, "code", type(exc).__name__)
    record("WS 恶意 Origin 1008", 1008, got, got == 1008)

    # 跨设备：A 的 cookie 连 B 的 device_id → 1008（api.py 直接拒）
    try:
        with client2.websocket_connect(
            "/ws/signaling/pad_B", headers={"origin": ORIGIN, "cookie": "device_session=tokA"}
        ):
            got = "connected"
    except Exception as exc:
        got = getattr(exc, "code", type(exc).__name__)
    record("WS 跨设备 cookie 1008", 1008, got, got == 1008)

    # 无 cookie → 1008
    try:
        with client2.websocket_connect("/ws/signaling/pad_A", headers={"origin": ORIGIN}):
            got = "connected"
    except Exception as exc:
        got = getattr(exc, "code", type(exc).__name__)
    record("WS 无凭证 1008", 1008, got, got == 1008)

    # 过期会话：token 撤销 → 1008
    auth2.revoked.add("tokA")
    try:
        with client2.websocket_connect(
            "/ws/signaling/pad_A", headers={"origin": ORIGIN, "cookie": "device_session=tokA"}
        ):
            got = "connected"
    except Exception as exc:
        got = getattr(exc, "code", type(exc).__name__)
    record("WS 过期会话 1008", 1008, got, got == 1008)

    failed = [r for r in results if not r[3]]
    print(f"\n总计 {len(results)} 项，失败 {len(failed)} 项")
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
