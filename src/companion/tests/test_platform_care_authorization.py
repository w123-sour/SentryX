"""F3 care 域资源级隔离回归：用真实 PlatformAuthorizer，不再用 fake 掩盖缺口。

覆盖 6.1 要求的越权/授权场景：护工跨楼栋读、医生读未绑定长者、设备 generic 模式、
本人与楼栋内放行；同时锁住工单类仍走领域层楼栋过滤（authorizer 只做角色白名单）。
"""

from __future__ import annotations

import pytest

from companion.care.api import ChangeIn, ChangeList, PlanChanges
from companion.contracts.ports import AuthContext
from companion.platform.authorizer import PlatformAuthorizer
from companion.platform.store import PlatformStore


def _actor(role: str, actor_id: str, **fields: object) -> AuthContext:
    fields.setdefault("identity_mode", "generic")
    return AuthContext(actor_id=actor_id, role=role, **fields)


def _staff_a() -> AuthContext:
    return _actor("staff", "staff_demo_a")


def _staff_b() -> AuthContext:
    return _actor("staff", "staff_demo_b")


def _doctor_a() -> AuthContext:
    return _actor("doctor", "doctor_demo_a")


def _device_verified() -> AuthContext:
    return _actor(
        "device",
        "pad_demo_01",
        device_id="pad_demo_01",
        elder_id="elder_demo_a",
        identity_mode="verified",
    )


def _device_generic() -> AuthContext:
    return _actor("device", "pad_anon_01", device_id="pad_anon_01")


@pytest.fixture
def authorizer() -> PlatformAuthorizer:
    return PlatformAuthorizer(PlatformStore())


@pytest.mark.parametrize(
    "operation",
    ["list_plans", "create_plan", "update_plan", "confirm_reminder", "list_health_records"],
)
async def test_path_elder_operations_are_resource_scoped(
    authorizer: PlatformAuthorizer, operation: str
) -> None:
    """path 带 elder_id 的 care 操作：楼栋内/本人放行，跨楼栋与跨人拒绝。

    ★ elder_demo_a 单人间绑定 room_a/building_a，是种子里唯一能反查到楼栋的长者；
      elder_demo_b 在双人间、设备未锁定个人，building_of_elder 返回 None，
      所以跨楼栋用例用 staff_b 读 elder_demo_a（真跨楼栋），而非读 elder_demo_b。
    """
    assert await authorizer.authorize(_staff_a(), operation, {"elder_id": "elder_demo_a"})
    assert not await authorizer.authorize(_staff_b(), operation, {"elder_id": "elder_demo_a"})
    assert await authorizer.authorize(_doctor_a(), operation, {"elder_id": "elder_demo_a"})
    assert not await authorizer.authorize(_doctor_a(), operation, {"elder_id": "elder_demo_b"})
    assert await authorizer.authorize(_device_verified(), operation, {"elder_id": "elder_demo_a"})
    assert not await authorizer.authorize(
        _device_verified(), operation, {"elder_id": "elder_demo_b"}
    )
    assert not await authorizer.authorize(
        _device_generic(), operation, {"elder_id": "elder_demo_a"}
    )


async def test_record_health_uses_server_injected_elder(authorizer: PlatformAuthorizer) -> None:
    """HealthIn 无 elder_id：设备只认服务端注入的 elder_id，generic 一律拒绝。"""
    assert await authorizer.authorize(_device_verified(), "record_health", {"body": object()})
    assert not await authorizer.authorize(_device_generic(), "record_health", {"body": object()})


async def test_list_plan_changes_filter_elder_is_scoped(authorizer: PlatformAuthorizer) -> None:
    """list_plan_changes：filters 带 elder_id 时按资源判定，不带时退回角色白名单。"""
    # ★ 同理：跨楼栋用 staff_b 读 elder_demo_a（真跨楼栋），而非无楼栋映射的 elder_demo_b
    scoped = ChangeList(elder_id="elder_demo_a")
    assert await authorizer.authorize(_staff_a(), "list_plan_changes", {"filters": scoped})
    assert not await authorizer.authorize(_staff_b(), "list_plan_changes", {"filters": scoped})
    assert await authorizer.authorize(_staff_a(), "list_plan_changes", {"filters": ChangeList()})


async def test_request_plan_change_body_elder_is_scoped(authorizer: PlatformAuthorizer) -> None:
    """request_plan_change：从 body(ChangeIn) 取 elder_id 做楼栋判定。"""
    changes = PlanChanges(medication_label="阿司匹林 100mg")
    own = ChangeIn(
        elder_id="elder_demo_a",
        plan_id="plan_001",
        base_plan_version=1,
        changes=changes,
        reason="调整剂量",
    )
    other = own.model_copy(update={"elder_id": "elder_demo_b"})
    assert await authorizer.authorize(_staff_a(), "request_plan_change", {"body": own})
    assert not await authorizer.authorize(_staff_a(), "request_plan_change", {"body": other})


@pytest.mark.parametrize(
    "operation",
    [
        "list_work_orders",
        "create_work_order",
        "get_work_order",
        "claim_work_order",
        "close_work_order",
    ],
)
async def test_work_order_ops_keep_role_gate(
    authorizer: PlatformAuthorizer, operation: str
) -> None:
    """工单类：authorizer 只按角色放行，行级楼栋过滤在 care 领域层（不在此重复拦）。"""
    assert await authorizer.authorize(_staff_a(), operation, {"order_id": "order_001"})
    assert await authorizer.authorize(_device_verified(), operation, {"order_id": "order_001"})
    assert not await authorizer.authorize(
        _actor("family", "family_demo_a"), operation, {"order_id": "order_001"}
    )
    assert not await authorizer.authorize(
        _actor("operator", "operator_demo_a"), operation, {"order_id": "order_001"}
    )


async def test_pending_health_reviews_is_staff_only(authorizer: PlatformAuthorizer) -> None:
    """E11 待复核清单：只有护工可进；医生健康历史权限不放宽，设备/家属/运营均拒绝。"""
    op = "list_pending_health_reviews"
    assert await authorizer.authorize(_staff_a(), op, {"filters": object()})
    assert await authorizer.authorize(_staff_b(), op, {"filters": object()})
    for actor in (
        _doctor_a(),
        _device_verified(),
        _device_generic(),
        _actor("family", "family_demo_a"),
        _actor("operator", "operator_demo_a"),
    ):
        assert not await authorizer.authorize(actor, op, {"filters": object()})
