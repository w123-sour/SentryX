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
