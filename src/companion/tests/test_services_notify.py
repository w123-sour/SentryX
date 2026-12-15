"""Day05 红测：模拟通知——无真实回执绝不 simulated_sent，同版本同渠道去重。"""

from datetime import date

from companion.contracts.ports import AuthContext
from companion.services.notify import NotificationRepo, NotifyService

ELDER_ID = "elder_demo_a"
DATE = date(2026, 12, 7)
OPERATOR = AuthContext(
    actor_id="ops_demo_01",
    role="operator",
    identity_mode="generic",
)
# 通知记录键封闭七个，与 simulated_notifications 表列同名（口径3，DB CHECK 同构）
RECORD_KEYS = {
    "elder_id",
    "business_date",
    "report_version",
    "channel",
    "status",
    "receipt_ref",
    "error_code",
}


class FakeSender:
    """模拟渠道适配器 Fake（口径3）：返回键封闭 {receipt_ref, error_code}。"""

    def __init__(self, result: dict[str, object]) -> None:
        self.result = result
        self.calls: list[tuple[str, str, date, int]] = []

    async def send(
        self, *, channel: str, elder_id: str, business_date: date, report_version: int
    ) -> dict[str, object]:
        self.calls.append((channel, elder_id, business_date, report_version))
        return self.result


def make_service(sender: FakeSender) -> NotifyService:
    """装配 NotifyService：注入模拟适配器与授权器 Fake，不依赖真实渠道。"""
    from companion.tests.test_services_report import FakeAuthorizer

    return NotifyService(
        repo=NotificationRepo(),
        sender=sender,
        authorizer=FakeAuthorizer("bound"),
    )


async def test_notify_requires_receipt() -> None:
    """三态与 DB CHECK 同构：无回执停 queued、报错误码落 failed、拿到真实回执才 simulated_sent。"""
    # 无回执 → 停在 queued，绝不 simulated_sent（红线）
    no_receipt = FakeSender({"receipt_ref": None, "error_code": None})
    queued = await make_service(no_receipt).notify_family(
        OPERATOR, ELDER_ID, DATE, 1, "official_account"
    )
    assert set(queued) == RECORD_KEYS
    assert queued["status"] == "queued"
    assert queued["receipt_ref"] is None and queued["error_code"] is None
    # 渠道故障 → failed，错误码取冻结五类
    failing = FakeSender({"receipt_ref": None, "error_code": "channel_unavailable"})
    failed = await make_service(failing).notify_family(
        OPERATOR, ELDER_ID, DATE, 1, "official_account"
    )
    assert failed["status"] == "failed" and failed["error_code"] == "channel_unavailable"
    assert failed["receipt_ref"] is None
    # 对照组：拿到真实回执才是 simulated_sent，且 receipt_ref 非空
    ok = FakeSender({"receipt_ref": "sim_rcpt_01", "error_code": None})
    sent = await make_service(ok).notify_family(OPERATOR, ELDER_ID, DATE, 1, "official_account")
    assert sent["status"] == "simulated_sent" and sent["receipt_ref"] == "sim_rcpt_01"
    assert sent["error_code"] is None


async def test_notify_dedup_by_version() -> None:
    """同 (elder_id, business_date, report_version, channel) 重放 → 只记一次、渠道只发一次。"""
    sender = FakeSender({"receipt_ref": "sim_rcpt_01", "error_code": None})
    service = make_service(sender)
    first = await service.notify_family(OPERATOR, ELDER_ID, DATE, 1, "official_account")
    replay = await service.notify_family(OPERATOR, ELDER_ID, DATE, 1, "official_account")
    assert replay == first  # 幂等返回原记录
    assert len(sender.calls) == 1  # 重放不重复发送
    assert first["status"] == "simulated_sent"


# ---------------------------------------------------------------------------
# Day08 红测段：SimulatedWeChatSender——模拟微信工具（Day09 真实 MCP 前置）
# 口径：产出真实模拟回执（红线"无回执绝不 simulated_sent"的回执来源）；
# receipt_ref 沿用冻结形态 mock_rcpt_<id>（member-01 口径 C）；错误码取冻结
# 五类；同一发送键确定性回执（与去重键同构，重放对账稳定）；故障可注入。
# ---------------------------------------------------------------------------

import re  # noqa: E402

import pytest  # noqa: E402

from companion.services.notify import SimulatedWeChatSender  # noqa: E402
from companion.tests.test_services_report import FakeAuthorizer  # noqa: E402

# 跨域值域双侧守卫（守则3）：与 member-01 口径 C / 0006 DB CHECK 同一字面量组
FROZEN_ERROR_CODES = {
    "channel_unavailable",
    "recipient_unreachable",
    "rate_limited",
    "template_mismatch",
    "unknown",
}


async def test_simulated_wechat_sender_returns_real_receipt() -> None:
    """成功回执：键封闭 {receipt_ref, error_code}、形态 mock_rcpt_<id>、同键确定性。"""
    sender = SimulatedWeChatSender()
    result = await sender.send(
        channel="official_account", elder_id=ELDER_ID, business_date=DATE, report_version=1
    )
    assert set(result) == {"receipt_ref", "error_code"}
    assert re.fullmatch(r"mock_rcpt_[0-9a-f]{12}", str(result["receipt_ref"]))
    assert result["error_code"] is None
    # 同一发送键确定性（与去重键同构，重放对账稳定）；换版本/渠道回执不同
    again = await sender.send(
        channel="official_account", elder_id=ELDER_ID, business_date=DATE, report_version=1
    )
    assert again == result
    other = await sender.send(
        channel="official_account", elder_id=ELDER_ID, business_date=DATE, report_version=2
    )
    assert other["receipt_ref"] != result["receipt_ref"]


async def test_simulated_wechat_sender_injectable_failure() -> None:
    """故障注入：错误码取冻结五类、回执为空（不冒充送达）；非法错误码构造即拒。"""
    assert SimulatedWeChatSender.ERROR_CODES == FROZEN_ERROR_CODES
    sender = SimulatedWeChatSender(fail_with="channel_unavailable")
    result = await sender.send(
        channel="official_account", elder_id=ELDER_ID, business_date=DATE, report_version=1
    )
    assert result == {"receipt_ref": None, "error_code": "channel_unavailable"}
    with pytest.raises(ValueError):
        SimulatedWeChatSender(fail_with="boom_not_frozen")


async def test_notify_with_simulated_wechat_marks_sent() -> None:
    """端到端：NotifyService + SimulatedWeChatSender → simulated_sent 落真实模拟回执。"""
    service = NotifyService(
        repo=NotificationRepo(),
        sender=SimulatedWeChatSender(),
        authorizer=FakeAuthorizer("bound"),
    )
    record = await service.notify_family(OPERATOR, ELDER_ID, DATE, 1, "official_account")
    assert record["status"] == "simulated_sent"
    assert re.fullmatch(r"mock_rcpt_[0-9a-f]{12}", str(record["receipt_ref"]))
    assert record["error_code"] is None


# ---------------------------------------------------------------------------
# Day09 红测段：notify_family 供出面（ServicesPort 直调，供成员 2 MCP 层消费）
# 三口径（2026-12-15 开工定案）：
# ①供出面 = ServicesPort.execute("notify_family", actor, args)，args 键封闭
#   {elder_id, business_date, report_version, channel}，返回七键记录裸 dict
#   （SupportGateway 直调先例）；MCP 协议包装与 Day02 receipt 映射归成员 2。
# ②回执映射冻结不动 Day02 合同：status=sent ⟺ simulated_sent、其余一律 failed
#   不冒充成功；notification_id 统一调 notification_id_for() 派生
#   （发送键确定性 notify_<sha12>，与回执 mock_rcpt_<sha12> 同键同构），禁自造。
# ③授权严格本人（Day02 工具合同逐字）：identity_mode=verified 且 elder_id
#   匹配才放行，generic / 跨人一律 403；业务层二次执行不单靠 authorizer。
# ---------------------------------------------------------------------------

from companion.platform.http import ContractError  # noqa: E402
from companion.services.notify import notification_id_for  # noqa: E402
from companion.services.port import ServicesPort  # noqa: E402
from companion.services.repos import MediaRepo  # noqa: E402

VERIFIED_SELF = AuthContext(
    actor_id="family_demo_a",
    role="family",
    elder_id=ELDER_ID,
    identity_mode="verified",
)
VERIFIED_OTHER = AuthContext(
    actor_id="family_demo_b",
    role="family",
    elder_id="elder_demo_b",
    identity_mode="verified",
)


def make_port(sender: FakeSender) -> ServicesPort:
    """装配供出面：注入模拟适配器，走 ServicesPort 直调合同。"""
    return ServicesPort(
        repo=MediaRepo(),
        authorizer=FakeAuthorizer("bound"),
        notifications=NotifyService(
            repo=NotificationRepo(), sender=sender, authorizer=FakeAuthorizer("bound")
        ),
    )


def notify_args() -> dict[str, object]:
    return {
        "elder_id": ELDER_ID,
        "business_date": DATE,
        "report_version": 1,
        "channel": "official_account",
    }


def test_notification_id_mapping_frozen() -> None:
    """口径②双侧守卫（本域侧）：notification_id 派生形态冻结、同键确定性、键敏感。"""
    nid = notification_id_for(ELDER_ID, DATE, 1, "official_account")
    assert re.fullmatch(r"notify_[0-9a-f]{12}", nid)
    # 同一发送键确定性（重放对账稳定）
    assert nid == notification_id_for(ELDER_ID, DATE, 1, "official_account")
    # 发送键任一维变化 → ID 变化（与去重键同构）
    assert nid != notification_id_for(ELDER_ID, DATE, 2, "official_account")
    assert nid != notification_id_for(ELDER_ID, DATE, 1, "app")
    assert nid != notification_id_for("elder_demo_b", DATE, 1, "official_account")
    assert nid != notification_id_for(ELDER_ID, date(2026, 12, 1), 1, "official_account")


async def test_notify_family_port_success() -> None:
    """供出面成功：七键记录、simulated_sent、真实模拟回执 + 派生通知 ID 对账。"""
    sender = FakeSender({"receipt_ref": "mock_rcpt_000000000001", "error_code": None})
    record = await make_port(sender).execute("notify_family", VERIFIED_SELF, notify_args())
    assert isinstance(record, dict)
    assert set(record) == RECORD_KEYS
    assert record["status"] == "simulated_sent"
    assert record["receipt_ref"] == "mock_rcpt_000000000001"
    assert record["error_code"] is None
    # 渠道收到正确载荷（channel 显式透传）
    assert sender.calls == [("official_account", ELDER_ID, DATE, 1)]


async def test_notify_family_port_failure_not_fake_sent() -> None:
    """供出面失败：错误码取冻结五类、回执为空走 failed——失败不冒充成功。"""
    sender = FakeSender({"receipt_ref": None, "error_code": "channel_unavailable"})
    record = await make_port(sender).execute("notify_family", VERIFIED_SELF, notify_args())
    assert isinstance(record, dict)
    assert record["status"] == "failed"
    assert record["error_code"] == "channel_unavailable"
    assert record["receipt_ref"] is None


async def test_notify_family_port_strict_self_only() -> None:
    """口径③严格本人：generic / 跨人 403，verified 本人对照组成功。"""
    port = make_port(FakeSender({"receipt_ref": "mock_rcpt_000000000001", "error_code": None}))
    # generic（含运营）→ 403
    with pytest.raises(ContractError) as exc:
        await port.execute("notify_family", OPERATOR, notify_args())
    assert exc.value.status_code == 403 and exc.value.code == "FORBIDDEN"
    # verified 跨人 → 403
    with pytest.raises(ContractError) as exc:
        await port.execute("notify_family", VERIFIED_OTHER, notify_args())
    assert exc.value.status_code == 403 and exc.value.code == "FORBIDDEN"
    # 对照组：verified 本人 → 成功
    record = await port.execute("notify_family", VERIFIED_SELF, notify_args())
    assert isinstance(record, dict)
    assert record["status"] == "simulated_sent"


async def test_notify_family_port_unassembled_503() -> None:
    """未装配模拟通知 → 503（对齐 get_daily_report 先例，不静默丢弃）。"""
    port = ServicesPort(repo=MediaRepo(), authorizer=FakeAuthorizer("bound"))
    with pytest.raises(ContractError) as exc:
        await port.execute("notify_family", VERIFIED_SELF, notify_args())
    assert exc.value.status_code == 503 and exc.value.code == "DEPENDENCY_UNAVAILABLE"


async def test_notify_family_port_dedup_replay() -> None:
    """去重：同 (elder, date, version, channel) 重放幂等返回原记录、渠道只发一次。"""
    sender = FakeSender({"receipt_ref": "mock_rcpt_000000000001", "error_code": None})
    port = make_port(sender)
    first = await port.execute("notify_family", VERIFIED_SELF, notify_args())
    replay = await port.execute("notify_family", VERIFIED_SELF, notify_args())
    assert replay == first  # 幂等返回原记录
    assert len(sender.calls) == 1  # 重放不重复发送


# ---------------------------------------------------------------------------
# Day09 授权侧守护段（成员1登记，与供出面守护双侧对账）：
# PlatformAuthorizer 真实判定——notify_family 严格本人（口径③），双闸第二道。
# 与 ServicesPort._notify_family 业务层二次校验同构：verified 且 elder_id
# 匹配才放行；generic / 跨人 / operator 一律 403。对照组与
# test_notify_family_port_strict_self_only 逐条对账（family verified 本人合法）。
# ---------------------------------------------------------------------------

from companion.tests.platform_fakes import memory_platform  # noqa: E402

DEVICE_SELF = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    elder_id=ELDER_ID,
    identity_mode="verified",
)
DEVICE_GENERIC = AuthContext(
    actor_id="pad_demo_02",
    role="device",
    device_id="pad_demo_02",
    identity_mode="generic",
)
DEVICE_CROSS = AuthContext(
    actor_id="pad_demo_01",
    role="device",
    device_id="pad_demo_01",
    elder_id="elder_demo_b",
    identity_mode="verified",
)
STAFF_GENERIC = AuthContext(actor_id="staff_demo_a", role="staff", identity_mode="generic")
DOCTOR_GENERIC = AuthContext(actor_id="doctor_demo_a", role="doctor", identity_mode="generic")


async def test_authorizer_notify_family_self_allowed() -> None:
    """本人放行：verified device 本人与 verified family 本人（供出面对照组角色）都放行。"""
    _, authorizer, _ = memory_platform()
    args: dict[str, object] = {"elder_id": ELDER_ID, "channel": "official_account"}
    assert await authorizer.authorize(DEVICE_SELF, "notify_family", args)
    assert await authorizer.authorize(VERIFIED_SELF, "notify_family", args)


async def test_authorizer_notify_family_others_denied() -> None:
    """generic / 跨人 / operator / staff / doctor 一律拒；缺 elder_id fail-closed。"""
    _, authorizer, _ = memory_platform()
    args: dict[str, object] = {"elder_id": ELDER_ID, "channel": "official_account"}
    denied = (
        DEVICE_GENERIC,
        DEVICE_CROSS,
        VERIFIED_OTHER,
        OPERATOR,
        STAFF_GENERIC,
        DOCTOR_GENERIC,
    )
    for actor in denied:
        assert not await authorizer.authorize(actor, "notify_family", args), actor.actor_id
    # elder_id 缺失 / 非 str：无角色白名单兜底，fail-closed
    assert not await authorizer.authorize(
        DEVICE_SELF, "notify_family", {"channel": "official_account"}
    )
    assert not await authorizer.authorize(DEVICE_SELF, "notify_family", {"elder_id": 123})


async def test_notify_family_real_authorizer_double_gate() -> None:
    """双闸对账：真实 Authorizer 装配供出面，场景与 FakeAuthorizer 守护逐条一致。"""
    _, authorizer, _ = memory_platform()
    sender = FakeSender({"receipt_ref": "mock_rcpt_000000000001", "error_code": None})
    port = ServicesPort(
        repo=MediaRepo(),
        authorizer=authorizer,
        notifications=NotifyService(repo=NotificationRepo(), sender=sender, authorizer=authorizer),
    )
    # verified family 本人 → 成功（与供出面对照组对账）
    record = await port.execute("notify_family", VERIFIED_SELF, notify_args())
    assert isinstance(record, dict)
    assert record["status"] == "simulated_sent"
    # generic operator / verified 跨人 → 403，被拒请求绝不触达渠道
    for actor in (OPERATOR, VERIFIED_OTHER):
        with pytest.raises(ContractError) as exc:
            await port.execute("notify_family", actor, notify_args())
        assert exc.value.status_code == 403 and exc.value.code == "FORBIDDEN"
    assert len(sender.calls) == 1
