"""Day02 MCP tool contracts and in-memory teaching adapters.

The dialogue domain only sees these protocols. Real MCP servers can replace the
fakes without changing routing, safety, or trace code.
"""

from __future__ import annotations

from typing import Literal, Protocol

from pydantic import Field

from companion.contracts.models import BusinessDate, Contract, Id, Text, Version
from companion.contracts.ports import AuthContext

WorkOrderKind = Literal[
    "missed_dose",
    "sensitive_event",
    "health_alert",
    "help_request",
    "identity_verify",
]


class ToolError(Exception):
    """Structured tool failure; the orchestrator turns it into a UX response."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class WeatherQuery(Contract):
    """Weather is public: it must never carry an elder identifier."""

    location: str = Field(min_length=1, max_length=128)


class WeatherReading(Contract):
    location: str
    summary: Text
    source: str


class WorkOrderRequest(Contract):
    kind: WorkOrderKind
    source_event_id: Id
    detail: Text


class WorkOrderReceipt(Contract):
    order_id: Id
    status: Literal["open", "in_progress", "closed"]


class FamilyReportRequest(Contract):
    elder_id: Id
    business_date: BusinessDate
    report_version: Version


class FamilyReportReceipt(Contract):
    notification_id: Id
    status: Literal["sent", "failed"]


class MediaChoice(Contract):
    media_id: Id
    title: Text
    media_type: Literal["opera", "movie"]


class WeatherTool(Protocol):
    async def read(self, query: WeatherQuery, auth_context: AuthContext) -> WeatherReading: ...


class WorkOrderTool(Protocol):
    async def create(
        self, request: WorkOrderRequest, auth_context: AuthContext
    ) -> WorkOrderReceipt: ...


class FamilyReportTool(Protocol):
    async def notify(
        self, request: FamilyReportRequest, auth_context: AuthContext
    ) -> FamilyReportReceipt: ...


class MedicationReader(Protocol):
    """只读取运行时身份本人的在用用药；elder_id 由 AuthContext 注入，不接受模型传入。"""

    async def list_active(self, auth_context: AuthContext) -> list[str]: ...


class MediaCatalog(Protocol):
    async def resolve(self, text: str) -> MediaChoice | None: ...


class StaticWeatherTool:
    """Teaching fixture; Day06 replaces this with the real weather MCP."""

    async def read(self, query: WeatherQuery, auth_context: AuthContext) -> WeatherReading:
        return WeatherReading(
            location=query.location,
            summary="今天晴，气温 18 到 24 度，适合在院子里走走。",
            source="teaching-fixture",
        )


class InMemoryMedicationReader:
    def __init__(self, plans: dict[str, list[str]] | None = None) -> None:
        self._plans = plans or {"elder_demo_a": ["降压药 1 片，早饭后服用"]}

    async def list_active(self, auth_context: AuthContext) -> list[str]:
        return list(self._plans.get(auth_context.elder_id or "", []))


class StaticMediaCatalog:
    """Only explicit, licensed teaching entries resolve; vague requests clarify.

    media_id 必须与 services 域教学片库（TEACHING_MEDIA + public/ 资产）一致：
    对话域给出不可播 ID 时，pad 拿到 404 只能提示“暂时播不了”，语音点播链路会断。
    片库当前只有京剧、昆曲、两条老电影，越剧/黄梅戏等无素材时诚实澄清，不冒充。
    """

    _ENTRIES: tuple[tuple[tuple[str, ...], MediaChoice], ...] = (
        (
            ("京剧", "武生", "亮相"),
            MediaChoice(
                media_id="media_opera_beijing_01", title="京剧·武生亮相", media_type="opera"
            ),
        ),
        (
            ("昆曲", "水袖"),
            MediaChoice(media_id="media_opera_kunqu_01", title="昆曲·水袖", media_type="opera"),
        ),
        (
            # “看片”保持澄清（冻结评测 cpx-clarify-004），只在明确剧种/题材时播放
            ("电影", "老电影", "影片"),
            MediaChoice(
                media_id="media_movie_old_01",
                title="老电影·竖屏胶片风格",
                media_type="movie",
            ),
        ),
        (
            # “放歌/听歌”按其口语含义落到戏曲唱段；片库没有音乐类素材
            ("放歌", "听歌", "唱歌", "唱个歌", "歌曲", "首歌", "音乐"),
            MediaChoice(
                media_id="media_opera_beijing_01", title="京剧·武生亮相", media_type="opera"
            ),
        ),
    )

    async def resolve(self, text: str) -> MediaChoice | None:
        for keywords, choice in self._ENTRIES:
            if any(keyword in text for keyword in keywords):
                return choice
        return None


class InMemoryWorkOrderTool:
    """Idempotent teaching adapter: same elder + source event returns one order."""

    def __init__(self) -> None:
        self.requests: list[tuple[AuthContext, WorkOrderRequest]] = []
        self._receipts: dict[tuple[str | None, str], WorkOrderReceipt] = {}

    async def create(
        self, request: WorkOrderRequest, auth_context: AuthContext
    ) -> WorkOrderReceipt:
        if auth_context.role not in {"device", "staff"}:
            raise ToolError("FORBIDDEN", "当前身份无权创建工单。")
        key = (auth_context.elder_id, request.source_event_id)
        existing = self._receipts.get(key)
        if existing is not None:
            return existing
        receipt = WorkOrderReceipt(order_id=f"wo_{len(self._receipts) + 1}", status="open")
        self._receipts[key] = receipt
        self.requests.append((auth_context, request))
        return receipt


class FailingWorkOrderTool:
    async def create(
        self, request: WorkOrderRequest, auth_context: AuthContext
    ) -> WorkOrderReceipt:
        raise ToolError("DEPENDENCY_UNAVAILABLE", "工单服务暂时不可用。")


class InMemoryFamilyReportTool:
    """Day02 contract fake（对话域测试/演示用）。

    模拟微信工具已在 services 域落地（SimulatedWeChatSender，PR#152）；
    Day09 真实模拟微信 MCP 接入后替换本假实现。
    """

    def __init__(self) -> None:
        self.requests: list[tuple[AuthContext, FamilyReportRequest]] = []
        self._receipts: dict[tuple[str, BusinessDate, int], FamilyReportReceipt] = {}

    async def notify(
        self, request: FamilyReportRequest, auth_context: AuthContext
    ) -> FamilyReportReceipt:
        if auth_context.identity_mode != "verified" or auth_context.elder_id != request.elder_id:
            raise ToolError("FORBIDDEN", "当前身份无权发送该长者的日报。")
        key = (request.elder_id, request.business_date, request.report_version)
        existing = self._receipts.get(key)
        if existing is not None:
            return existing
        receipt = FamilyReportReceipt(
            notification_id=f"notify_{len(self._receipts) + 1}", status="sent"
        )
        self._receipts[key] = receipt
        self.requests.append((auth_context, request))
        return receipt
