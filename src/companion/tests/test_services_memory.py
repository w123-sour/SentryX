"""Day02 G1 红测：SupportGateway 同人偏好读写、空态与 generic 拒绝。"""

import pytest

from companion.contracts.ports import AuthContext

VERIFIED = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    elder_id="elder_demo_a",
    identity_mode="verified",
)
GENERIC = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    identity_mode="generic",
)


async def test_remember_and_recall_preference() -> None:
    """写入 preferred_name 后可召回恰好一条 active；未写入时是空态不是报错。"""
    from companion.services.memory import SupportGateway
    from companion.services.repos import PreferenceRepo
    from companion.tests.test_services_contract import SUPPORT_GATEWAY_SAMPLES

    gateway = SupportGateway(repo=PreferenceRepo())
    # 跨文件对账（空态）：实现返回形状与已冻结样例一致（裸 list []），样例改动即红
    assert (
        await gateway.get_preferences(VERIFIED)
        == SUPPORT_GATEWAY_SAMPLES["preference_empty"]["response"]
    )
    written = await gateway.remember_preference("preferred_name", "王阿姨", "evt_demo_01", VERIFIED)
    assert set(written) == {"elder_id", "key", "value", "status", "source_event_id"}
    assert written["key"] == "preferred_name"
    assert written["value"] == "王阿姨"
    assert written["status"] == "active"
    assert written["source_event_id"] == "evt_demo_01"
    recalled = await gateway.get_preferences(VERIFIED)
    assert recalled == [written]
    # 跨文件对账（普通）：裸 list 五键记录，与样例完全一致
    assert recalled == SUPPORT_GATEWAY_SAMPLES["preference_normal"]["response"]


async def test_generic_mode_cannot_read_preferences() -> None:
    """generic 会话无 elder_id，读写个人偏好都抛 PreferenceDenied(FORBIDDEN)。"""
    from companion.services.memory import PreferenceDenied, SupportGateway
    from companion.services.repos import PreferenceRepo

    gateway = SupportGateway(repo=PreferenceRepo())
    with pytest.raises(PreferenceDenied) as failure:
        await gateway.get_preferences(GENERIC)
    assert failure.value.code == "FORBIDDEN"
    with pytest.raises(PreferenceDenied):
        await gateway.remember_preference("preferred_name", "王阿姨", "evt_demo_01", GENERIC)
