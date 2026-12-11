"""共享平台测试替身：供跨域测试复用，默认拒绝、白名单放行。

新跨域测试优先用这里的 FakeAuth / memory_platform，不要各自再写一份；
现有各域测试保持不动，避免跨域冲突。真实权限语义仍以 PlatformAuthorizer 为准。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

from companion.contracts.ports import AuthContext, DeviceLoginIn, LoginIn, LoginOut, PersonaRef
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.port import PlatformPort
from companion.platform.store import PlatformStore


class FakeAuth:
    """角色 + 操作白名单的授权替身；白名单外一律 False（fail-closed）。"""

    def __init__(self, role: str = "operator", allow: frozenset[str] = frozenset()) -> None:
        self._role = role
        self._allow = allow

    async def login(self, payload: LoginIn) -> LoginOut | None:
        return None

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        return None

    async def persona_for(self, actor: AuthContext) -> PersonaRef | None:
        return None

    async def authenticate(self, token: str) -> AuthContext | None:
        if not token:
            return None
        return AuthContext(actor_id="fake", role=self._role, identity_mode="generic")

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        return operation in self._allow


def memory_platform() -> tuple[PlatformStore, PlatformAuthorizer, PlatformPort]:
    """一套内存平台装配：仓储 + 真实授权器 + 真实端口，供跨域测试直接注入。"""
    store = PlatformStore()
    return store, PlatformAuthorizer(store), PlatformPort(store)
