"""signaling 资源级授权：只允许设备本人，其他角色与其他设备一律拒绝。"""

from __future__ import annotations

from companion.contracts.ports import AuthContext
from companion.tests.platform_fakes import memory_platform


def _device(device_id: str = "pad_1") -> AuthContext:
    return AuthContext(
        actor_id=device_id,
        role="device",
        device_id=device_id,
        room_id="room_1",
        identity_mode="generic",
    )


async def test_device_can_open_own_signaling() -> None:
    _, authorizer, _ = memory_platform()
    assert await authorizer.authorize(_device(), "signaling", {"device_id": "pad_1"})


async def test_other_device_is_rejected() -> None:
    _, authorizer, _ = memory_platform()
    assert not await authorizer.authorize(_device(), "signaling", {"device_id": "pad_2"})


async def test_non_device_role_is_rejected() -> None:
    _, authorizer, _ = memory_platform()
    actor = AuthContext(
        actor_id="fam_1",
        role="family",
        elder_id="elder_1",
        identity_mode="verified",
    )
    assert not await authorizer.authorize(actor, "signaling", {"device_id": "pad_1"})
