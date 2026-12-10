"""Day05 模拟通知：服务端授权 → 业务去重 → 模拟适配器 → 真实回执才 simulated_sent。

状态三态与 DB CHECK `ck_simulated_notifications_receipt` 同构（口径3）：
queued 全空 / simulated_sent 回执非空 / failed 错误码非空，无回执绝不 simulated_sent。
"""

from datetime import date
from typing import Protocol

from companion.contracts.ports import AuthContext, Authorizer
from companion.platform.http import ContractError


class SimulatedSender(Protocol):
    """模拟渠道适配器直调合同（口径3）：返回键封闭 {receipt_ref, error_code}。"""

    async def send(
        self, *, channel: str, elder_id: str, business_date: date, report_version: int
    ) -> dict[str, object]: ...


class NotificationRepo:
    """内存仓储：按 (elder_id, business_date, report_version, channel) 唯一，重放幂等。"""

    def __init__(self) -> None:
        self._records: dict[tuple[str, date, int, str], dict[str, object]] = {}

    def get(
        self, elder_id: str, business_date: date, report_version: int, channel: str
    ) -> dict[str, object] | None:
        return self._records.get((elder_id, business_date, report_version, channel))

    def save(
        self,
        elder_id: str,
        business_date: date,
        report_version: int,
        channel: str,
        record: dict[str, object],
    ) -> dict[str, object]:
        self._records[(elder_id, business_date, report_version, channel)] = record
        return record


class NotifyService:
    """家属日报模拟通知：授权 → 去重 → 模拟发送 → 按回执落状态（记录键封闭七个）。"""

    def __init__(
        self, repo: NotificationRepo, sender: SimulatedSender, authorizer: Authorizer
    ) -> None:
        self._repo = repo
        self._sender = sender
        self._authorizer = authorizer

    async def notify_family(
        self,
        actor: AuthContext,
        elder_id: str,
        business_date: date,
        report_version: int,
        channel: str,
    ) -> dict[str, object]:
        # 1) 服务端授权
        if not await self._authorizer.authorize(
            actor, "notify_family", {"elder_id": elder_id, "channel": channel}
        ):
            raise ContractError(403, "FORBIDDEN", "当前身份无权发送此通知。")
        # 2) 业务去重：同 (报告版本, 渠道) 重放幂等，不重复发送
        existing = self._repo.get(elder_id, business_date, report_version, channel)
        if existing is not None:
            return existing
        # 3) 模拟适配器
        result = await self._sender.send(
            channel=channel,
            elder_id=elder_id,
            business_date=business_date,
            report_version=report_version,
        )
        receipt_ref = result.get("receipt_ref")
        error_code = result.get("error_code")
        # 4) 真实回执才 simulated_sent（红线）；错误码落 failed；无回执停 queued
        if receipt_ref:
            status: str = "simulated_sent"
        elif error_code:
            status = "failed"
        else:
            status = "queued"
        record: dict[str, object] = {
            "elder_id": elder_id,
            "business_date": business_date,
            "report_version": report_version,
            "channel": channel,
            "status": status,
            "receipt_ref": receipt_ref if receipt_ref else None,
            "error_code": error_code if error_code else None,
        }
        return self._repo.save(elder_id, business_date, report_version, channel, record)
