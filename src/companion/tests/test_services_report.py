"""Day01 日报事实夹具：成员 3 合同字段的两组样本，与 DailyReport 校验器自洽。"""

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from companion.services.api import DailyReport

# 沿用 contracts/fixtures/http.examples.json 已有值
ELDER_ID = "elder_demo_a"
DATE_WITH_FACTS = date(2026, 12, 7)  # "2026-12-07"：有事实 → 对应 ready
DATE_EMPTY = date(2026, 12, 1)  # "2026-12-01"：事实为空 → 对应 empty

# 成员 3 的 DailyFact 合同字段（不读他的 ORM/数据库，只按合同字段构造）
FACT_FIELDS = {"source_id", "kind", "occurred_at", "summary_fragment"}
# kind 枚举已冻结：medication / health / follow_up，禁止再引入 meal、activity 等旧值
FACT_KINDS = {"medication", "health", "follow_up"}
# occurred_at 必须带时区，序列化统一用 UTC（Z）；business_date 边界按 Asia/Shanghai 划
# 值与 contracts/fixtures/care.day01.json 的 daily_facts / daily_facts_empty 段逐字段对齐
# （成员 3 修订提交 49b3cc5，即他口头说的 83047fb），Day07 联调直接做 diff
DAILY_FACTS: dict[date, list[dict[str, str]]] = {
    DATE_WITH_FACTS: [
        {
            "source_id": "reminder_demo_01",
            "kind": "medication",
            "occurred_at": "2026-12-07T00:01:00Z",  # 北京时间 08:01
            "summary_fragment": "长者自述已服。",
        },
        {
            "source_id": "health_demo_01",
            "kind": "health",
            "occurred_at": "2026-12-07T11:00:00Z",  # 北京时间 19:00
            "summary_fragment": "已完成健康自报，部分项目缺项。",
        },
        {
            "source_id": "follow_up_demo_01",
            "kind": "follow_up",
            "occurred_at": "2026-12-07T12:00:00Z",  # 北京时间 20:00
            "summary_fragment": "护工已完成人工跟进。",
        },
    ],
    DATE_EMPTY: [],
}


def test_daily_fact_fixture_shape() -> None:
    """夹具字段与成员 3 合同一致；kind 三类齐全，occurred_at 带时区且按 UTC 序列化。"""
    assert DAILY_FACTS[DATE_EMPTY] == []
    facts = DAILY_FACTS[DATE_WITH_FACTS]
    assert len(facts) == 3  # 成员 3 已拍板：固定三条，medication/health/follow_up 各一
    kinds: set[str] = set()
    for fact in facts:
        assert set(fact) == FACT_FIELDS
        kinds.add(fact["kind"])
        assert fact["kind"] in FACT_KINDS
        occurred_at = datetime.fromisoformat(fact["occurred_at"].replace("Z", "+00:00"))
        assert occurred_at.utcoffset() is not None  # 必须带时区
        assert occurred_at.astimezone(UTC).isoformat().endswith("+00:00")  # 序列化统一 UTC
    assert kinds == FACT_KINDS


def test_fixture_aligns_with_daily_report_validator() -> None:
    """夹具形状与 DailyReport 校验器一致：有事实→ready 必有摘要+版本；空日→三无。"""
    facts = DAILY_FACTS[DATE_WITH_FACTS]
    ready = DailyReport.model_validate(
        {
            "elder_id": ELDER_ID,
            "business_date": DATE_WITH_FACTS,
            "status": "ready",
            "summary": f"今日有 {len(facts)} 条生活记录。",
            "report_version": 1,
        }
    )
    assert ready.status == "ready" and ready.report_version is not None
    assert ready.audio_url is None  # ready 的音频允许为空

    empty = DailyReport.model_validate(
        {"elder_id": ELDER_ID, "business_date": DATE_EMPTY, "status": "empty"}
    )
    assert (empty.summary, empty.audio_url, empty.report_version) == (None, None, None)


def test_empty_day_fixture_rejects_fake_content() -> None:
    """空日禁止虚假数据：空事实组既不能伪装 ready，也不能带内容。"""
    assert DAILY_FACTS[DATE_EMPTY] == []
    with pytest.raises(ValidationError):
        DailyReport.model_validate(
            {
                "elder_id": ELDER_ID,
                "business_date": DATE_EMPTY,
                "status": "ready",
                "summary": "空日伪造摘要",
            }
        )
    with pytest.raises(ValidationError):
        DailyReport.model_validate(
            {
                "elder_id": ELDER_ID,
                "business_date": DATE_EMPTY,
                "status": "empty",
                "summary": "空日带摘要",
            }
        )


# ---------------------------------------------------------------------------
# Day04 红测：日报三连（ready/empty/脱敏）+ 样例跨文件对账守卫
# ---------------------------------------------------------------------------

from pathlib import Path  # noqa: E402

from companion.contracts.ports import AuthContext, PersonaRef  # noqa: E402
from companion.services.port import ServicesPort  # noqa: E402

FIXTURES = Path(__file__).resolve().parents[3] / "contracts" / "fixtures"
FAMILY = AuthContext(
    actor_id="family_demo_01",
    role="family",
    elder_id=ELDER_ID,
    identity_mode="verified",
)


class FakeCareGateway:
    """成员 3 CareGateway.daily_facts 直调合同的 Fake：按夹具吐 DailyFact 列表。"""

    def __init__(self, facts: dict[date, list[dict[str, str]]]) -> None:
        self._facts = facts

    async def daily_facts(self, elder_id: str, business_date: date) -> list[dict[str, str]]:
        return self._facts.get(business_date, [])


def make_port(facts: dict[date, list[dict[str, str]]]) -> ServicesPort:
    """装配 ServicesPort：日报服务注入 DailyFact Fake，不依赖成员 3 实时服务。"""
    from companion.services.report import DailyReportRepo, ReportService
    from companion.services.repos import MediaRepo

    return ServicesPort(
        repo=MediaRepo(),
        reports=ReportService(repo=DailyReportRepo(), care=FakeCareGateway(facts)),
    )


async def test_report_ready_from_facts() -> None:
    """DATE_WITH_FACTS 有 3 条事实 → status=ready、summary 非空、report_version≥1。"""
    from companion.services.api import DailyReport, ReportFilters

    port = make_port(DAILY_FACTS)
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_WITH_FACTS)},
    )
    assert isinstance(report, DailyReport)
    assert report.status == "ready"
    assert report.summary  # 非空
    assert report.report_version is not None and report.report_version >= 1


async def test_report_empty_day() -> None:
    """DATE_EMPTY 无事实 → empty 三无（summary/audio_url/report_version 全 null，E19）。"""
    from companion.services.api import DailyReport, ReportFilters

    port = make_port(DAILY_FACTS)
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_EMPTY)},
    )
    assert isinstance(report, DailyReport)
    assert report.status == "empty"
    assert (report.summary, report.audio_url, report.report_version) == (None, None, None)


async def test_report_summary_is_desensitized() -> None:
    """摘要只取 summary_fragment 与条数：用药明细、健康原始数值、来源与时间戳一律不得出现。"""
    from companion.services.api import DailyReport, ReportFilters

    sensitive_facts = {
        DATE_WITH_FACTS: [
            {
                "source_id": "med_plan_demo_01",
                "kind": "medication",
                "occurred_at": "2026-12-07T00:01:00Z",
                "summary_fragment": "长者自述已服。",
                # 模拟成员 3 原始记录里的敏感明细，绝不允许漏进摘要
                "drug_name": "氨氯地平",
                "dose": "5mg",
                "bp": "165/95",
            }
        ]
    }
    port = make_port(sensitive_facts)
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_WITH_FACTS)},
    )
    assert isinstance(report, DailyReport)
    summary = report.summary
    assert summary is not None
    for leak in ("氨氯地平", "5mg", "165/95", "med_plan_demo_01", "2026-12-07T"):
        assert leak not in summary, f"摘要泄露敏感字段：{leak}"
    assert "长者自述已服。" in summary  # 脱敏片段本身要保留


def test_http_samples_align_with_report_builder() -> None:
    """守则2 样例即测试：http.examples.json 日报样例穿真实现比对，且与 HTTP_SAMPLES 双侧守卫。"""
    import json

    from companion.services.report import build_summary
    from companion.tests.test_services_contract import HTTP_SAMPLES

    samples = json.loads((FIXTURES / "http.examples.json").read_text(encoding="utf-8"))
    # ready 样例：日期与夹具语义一致（12-07 有事实），摘要与真实现产物全等
    ready_sample = samples["family_report_ready"]["response"]
    assert ready_sample["error"] is None
    ready = DailyReport.model_validate(ready_sample["data"])
    assert ready.business_date == DATE_WITH_FACTS and ready.status == "ready"
    assert ready.summary == build_summary(DAILY_FACTS[DATE_WITH_FACTS])
    # empty 样例：日期必须是 DATE_EMPTY（12-01），三无
    empty_sample = samples["family_report_empty"]["response"]
    assert empty_sample["error"] is None
    empty = DailyReport.model_validate(empty_sample["data"])
    assert empty.business_date == DATE_EMPTY
    assert (empty.summary, empty.audio_url, empty.report_version) == (None, None, None)
    # 403 / 无音频 两类与冻结的 HTTP_SAMPLES 逐字一致（任一侧漂移即红）
    for name in ("family_report_forbidden", "family_report_audio_missing"):
        assert samples[name]["response"] == HTTP_SAMPLES[name]["response"], name


# ---------------------------------------------------------------------------
# Day05 红测：家属绑定过滤 + 音频分支（G2，E20）
# 口径已钉：audio_url = 本端点 + format=audio + 短寿命 token（同构 /stream 三钉）；
# TTS 消费 TtsAdapter 接口；三态与 DB CHECK ck_simulated_notifications_receipt 同构。
# ---------------------------------------------------------------------------

from companion.contracts.ports import (  # noqa: E402
    DeviceLoginIn,
    LoginIn,
    LoginOut,
)
from companion.infra.adapters.base import TtsAdapter  # noqa: E402
from companion.platform.http import ContractError  # noqa: E402
from companion.services.api import ReportFilters  # noqa: E402

# 未绑定家属两种形态：generic（无 elder）与绑了别人（elder 不匹配），都必须 403
GENERIC_FAMILY = AuthContext(
    actor_id="family_demo_02",
    role="family",
    identity_mode="generic",
)
OTHER_FAMILY = AuthContext(
    actor_id="family_demo_03",
    role="family",
    elder_id="elder_demo_b",
    identity_mode="verified",
)


class FakeAuthorizer:
    """Authorizer 直调合同 Fake：bound/unbound/revoked 三态驱动授权结果。"""

    def __init__(self, state: str = "bound") -> None:
        self.state = state
        self.calls: list[tuple[str, str]] = []

    async def persona_for(self, actor: AuthContext) -> PersonaRef | None:
        return None

    async def authenticate(self, token: str) -> AuthContext | None:
        return None

    async def authorize(
        self, actor: AuthContext, operation: str, arguments: dict[str, object]
    ) -> bool:
        self.calls.append((operation, actor.actor_id))
        return self.state == "bound"

    async def login(self, payload: LoginIn) -> LoginOut | None:
        return None

    async def login_device(self, payload: DeviceLoginIn) -> LoginOut | None:
        return None


class RecordingTts(TtsAdapter):
    """记录型 TTS Fake（登记点 1）：捕获送入的文本，返回占位音频字节。"""

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def synthesize(self, text: str, *, voice_id: str) -> bytes:
        self.texts.append(text)
        return b"<tts-audio>"


class RaisingTts(TtsAdapter):
    """云端调用失败的 TTS Fake：触发降级纯文字分支。"""

    async def synthesize(self, text: str, *, voice_id: str) -> bytes:
        raise RuntimeError("TTS 云端调用失败")


def make_report_port(
    facts: dict[date, list[dict[str, str]]],
    *,
    tts: TtsAdapter,
    authorizer: FakeAuthorizer,
) -> ServicesPort:
    """Day05 装配：日报服务带 TTS，Port 带授权器（绑定过滤在业务层二次执行）。"""
    from companion.services.report import DailyReportRepo, ReportService
    from companion.services.repos import MediaRepo

    return ServicesPort(
        repo=MediaRepo(),
        reports=ReportService(repo=DailyReportRepo(), care=FakeCareGateway(facts), tts=tts),
        authorizer=authorizer,
    )


async def test_family_can_read_bound_report() -> None:
    """E20 正面：绑定家属（family + verified elder_id）读自己的日报 → 成功返回。"""
    port = make_report_port(DAILY_FACTS, tts=RecordingTts(), authorizer=FakeAuthorizer("bound"))
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_WITH_FACTS)},
    )
    assert isinstance(report, DailyReport)
    assert report.elder_id == ELDER_ID and report.status == "ready"


async def test_unbound_family_403_json_and_audio() -> None:
    """E20 反面：未绑定家属（generic 或绑了别人）json/audio 双通道都 403 FORBIDDEN。"""
    port = make_report_port(DAILY_FACTS, tts=RecordingTts(), authorizer=FakeAuthorizer("bound"))
    for actor in (GENERIC_FAMILY, OTHER_FAMILY):
        for fmt in ("json", "audio"):
            with pytest.raises(ContractError) as failure:
                await port.execute(
                    "get_daily_report",
                    actor,
                    {
                        "filters": ReportFilters(
                            elder_id=ELDER_ID, business_date=DATE_WITH_FACTS, format=fmt
                        )
                    },
                )
            assert failure.value.status_code == 403
            assert failure.value.code == "FORBIDDEN"


async def test_revoked_binding_denied() -> None:
    """绑定撤销（FakeAuthorizer 返回撤销态）→ 403（Day02 裁决排期守护测试）。"""
    port = make_report_port(DAILY_FACTS, tts=RecordingTts(), authorizer=FakeAuthorizer("revoked"))
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "get_daily_report",
            FAMILY,
            {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_WITH_FACTS)},
        )
    assert failure.value.status_code == 403 and failure.value.code == "FORBIDDEN"


async def test_audio_missing_404() -> None:
    """已授权但该日期无音频 → format=audio 404 NOT_FOUND；json 里 audio_url 为 null。"""
    port = make_report_port(DAILY_FACTS, tts=RecordingTts(), authorizer=FakeAuthorizer("bound"))
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_EMPTY)},
    )
    assert isinstance(report, DailyReport) and report.audio_url is None
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "get_daily_report",
            FAMILY,
            {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_EMPTY, format="audio")},
        )
    assert failure.value.status_code == 404 and failure.value.code == "NOT_FOUND"


async def test_audio_fail_keeps_text_ready() -> None:
    """TTS Fake 抛错 → 文字仍 ready、summary 在、audio_url null（降级纯文字，不虚假完成）。"""
    port = make_report_port(DAILY_FACTS, tts=RaisingTts(), authorizer=FakeAuthorizer("bound"))
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_WITH_FACTS)},
    )
    assert isinstance(report, DailyReport)
    assert report.status == "ready" and report.summary and report.audio_url is None
    with pytest.raises(ContractError) as failure:
        await port.execute(
            "get_daily_report",
            FAMILY,
            {
                "filters": ReportFilters(
                    elder_id=ELDER_ID, business_date=DATE_WITH_FACTS, format="audio"
                )
            },
        )
    assert failure.value.status_code == 404 and failure.value.code == "NOT_FOUND"


async def test_tts_receives_only_desensitized_summary() -> None:
    """登记点 1：送入 TTS 的文本 == 日报 summary 且黑名单不中；audio_url 指向本端点 audio 模式。"""
    from fastapi import Response

    sensitive_facts = {
        DATE_WITH_FACTS: [
            {
                "source_id": "med_plan_demo_01",
                "kind": "medication",
                "occurred_at": "2026-12-07T00:01:00Z",
                "summary_fragment": "长者自述已服。",
                "drug_name": "氨氯地平",
                "dose": "5mg",
                "bp": "165/95",
            }
        ]
    }
    tts = RecordingTts()
    port = make_report_port(sensitive_facts, tts=tts, authorizer=FakeAuthorizer("bound"))
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_WITH_FACTS)},
    )
    assert isinstance(report, DailyReport) and report.audio_url is not None
    # 送入 TTS 的只能是已生成的脱敏摘要，一字不多一字不少
    assert tts.texts == [report.summary]
    for leak in ("氨氯地平", "5mg", "165/95", "med_plan_demo_01", "2026-12-07T"):
        assert leak not in tts.texts[0], f"送入 TTS 的文本泄露敏感字段：{leak}"
    # 口径1 形态冻结（F6 裁决 A）：公开验签端点 + business_date + 短寿命 token
    assert report.audio_url.startswith(f"/report-audio/{ELDER_ID}")
    assert f"business_date={DATE_WITH_FACTS.isoformat()}" in report.audio_url
    assert "token=" in report.audio_url
    # 音频取用走同一端点 audio 模式，拿到真实字节
    audio = await port.execute(
        "get_daily_report",
        FAMILY,
        {
            "filters": ReportFilters(
                elder_id=ELDER_ID, business_date=DATE_WITH_FACTS, format="audio"
            )
        },
    )
    assert isinstance(audio, Response) and audio.body == b"<tts-audio>"


# ---------------------------------------------------------------------------
# Day06 红测：事实指纹——重放不升版本不重复触达、事实变化升版且音频作废重合成
# 口径（2026-12-11 用户拍板）：指纹四字段全参与（source_id/kind/occurred_at/summary_fragment，
# build_summary 的零读取红线不变，指纹是独立函数）；指纹相同不升版本不重合成；
# 事实变化 → report_version +1、旧音频作废重合成（补音频不升版口径不变）。
# ---------------------------------------------------------------------------

from companion.services.notify import NotificationRepo, NotifyService  # noqa: E402
from companion.services.report import (  # noqa: E402
    DailyReportRepo,
    ReportService,
    build_summary,
)


class RecordingSender:
    """模拟渠道适配器 Fake：记录发送次数，返回真实回执（供去重断言）。"""

    def __init__(self) -> None:
        self.calls = 0

    async def send(
        self, *, channel: str, elder_id: str, business_date: date, report_version: int
    ) -> dict[str, object]:
        self.calls += 1
        return {"receipt_ref": f"rcpt_demo_{self.calls}", "error_code": None}


class CountingTts(TtsAdapter):
    """逐次返回不同字节的 TTS Fake：可证明音频已作废重合成，不是沿用旧字节。"""

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def synthesize(self, text: str, *, voice_id: str) -> bytes:
        self.texts.append(text)
        return f"<tts-audio-{len(self.texts)}>".encode()


async def test_replay_generation_keeps_version() -> None:
    """同 (elder_id, business_date) 再次生成：事实未变化 → 版本不变、不产生第二次通知。"""
    tts = CountingTts()
    service = ReportService(repo=DailyReportRepo(), care=FakeCareGateway(DAILY_FACTS), tts=tts)
    first = await service.get_report(ELDER_ID, DATE_WITH_FACTS, binding_version=1)
    assert first.report_version == 1
    sender = RecordingSender()
    notify = NotifyService(
        repo=NotificationRepo(), sender=sender, authorizer=FakeAuthorizer("bound")
    )
    record1 = await notify.notify_family(FAMILY, ELDER_ID, DATE_WITH_FACTS, 1, "app")
    # 重放生成：事实未变化 → 指纹相同，版本与内容原样返回
    replay = await service.get_report(ELDER_ID, DATE_WITH_FACTS, binding_version=1)
    assert replay.report_version == first.report_version == 1
    assert replay.summary == first.summary
    assert len(tts.texts) == 1  # 指纹相同不重合成
    # 重放触达：同 (报告版本, 渠道) 去重，不产生第二次通知
    record2 = await notify.notify_family(
        FAMILY, ELDER_ID, DATE_WITH_FACTS, replay.report_version, "app"
    )
    assert record2 == record1
    assert sender.calls == 1


async def test_facts_change_bumps_version() -> None:
    """换一组不同 DailyFact → 版本递增、旧音频作废重合成。

    指纹口径四字段全参与：逐一单独改动 source_id / kind / occurred_at / summary_fragment
    都必须升版——前三者不改摘要文本，正是"参与指纹"的证明面（摘要相同 ≠ 事实相同）。
    """
    base = DAILY_FACTS[DATE_WITH_FACTS]
    mutations = [
        ("source_id", "reminder_demo_01", "reminder_demo_99"),
        ("kind", "medication", "health"),
        ("occurred_at", "2026-12-07T00:01:00Z", "2026-12-07T00:02:00Z"),
        ("summary_fragment", "长者自述已服。", "长者自述未服。"),
    ]
    for field, old, new in mutations:
        changed = [dict(fact) for fact in base]
        assert changed[0][field] == old
        changed[0][field] = new
        facts: dict[date, list[dict[str, str]]] = {DATE_WITH_FACTS: [dict(f) for f in base]}
        tts = CountingTts()
        service = ReportService(repo=DailyReportRepo(), care=FakeCareGateway(facts), tts=tts)
        first = await service.get_report(ELDER_ID, DATE_WITH_FACTS, binding_version=1)
        assert first.report_version == 1
        assert service.audio_bytes(ELDER_ID, DATE_WITH_FACTS) == b"<tts-audio-1>"
        # 换事实组（仅动一个字段）
        facts[DATE_WITH_FACTS] = changed
        second = await service.get_report(ELDER_ID, DATE_WITH_FACTS, binding_version=1)
        assert second.report_version == 2, f"字段 {field} 未参与指纹：相同摘要被误判为重放"
        assert second.summary == build_summary(changed)
        assert second.audio_url is not None  # 音频作废后重新合成出新地址
        assert service.audio_bytes(ELDER_ID, DATE_WITH_FACTS) == b"<tts-audio-2>"
        assert len(tts.texts) == 2


def test_ready_with_audio_sample_has_frozen_url_shape() -> None:
    """第五类样例 family_report_ready_with_audio：ready+音频全形态，audio_url 走冻结 token 形态。

    既有 ready 类保持 null（TTS 降级演示不动），本样例补"ready 带音频"的形状示范（样例即测试）。
    """
    import json

    samples = json.loads((FIXTURES / "http.examples.json").read_text(encoding="utf-8"))
    sample = samples["family_report_ready_with_audio"]["response"]
    assert sample["error"] is None
    ready = DailyReport.model_validate(sample["data"])
    assert ready.status == "ready" and ready.audio_url is not None
    # 冻结形态可观测三段（F6 裁决 A）：公开验签端点 + business_date + 短寿命 token
    assert ready.audio_url.startswith(f"/report-audio/{ELDER_ID}")
    assert f"business_date={DATE_WITH_FACTS.isoformat()}" in ready.audio_url
    assert "token=" in ready.audio_url
    # 摘要与真实现产物全等（样例即测试）
    assert ready.summary == build_summary(DAILY_FACTS[DATE_WITH_FACTS])
    # ready 降级演示样本保持不动："ready 音频允许为空"口径继续有效
    degraded = DailyReport.model_validate(samples["family_report_ready"]["response"]["data"])
    assert degraded.audio_url is None


# ---------------------------------------------------------------------------
# PR#132 评审尾巴守护（2026-12-14）：build_summary 超限降级两分支
# 背景：接真实事实后摘要可撞 DailyReport.summary 1000 字上限；PR#132 为
# build_summary 加"同类计数聚合 → 仍超则只留条数"两级降级（Day04 确定性拼接口径的扩展，
# 消费方回签=PR#132 评审）。聚合分支守护在 test_care_daily_facts.py，本段补 prefix 降级分支。
# ---------------------------------------------------------------------------


def test_summary_falls_back_to_count_when_grouping_still_too_long() -> None:
    """分组后仍超 1000 → 只留条数前缀：内容全量脱敏降级，绝不截半句泄露残片。"""
    facts = [{"summary_fragment": f"跟进事项{i}。"} for i in range(200)]
    summary = build_summary(facts)
    assert summary == "今日有 200 条生活记录。"
    assert len(summary) <= 1000  # DailyReport.summary 的 Text 上限红线


# ---------------------------------------------------------------------------
# F6 成员5部分（2026-12-11 裁决 A）：/report-audio 验签端点的直调合同
# 端点侧（成员1）验签 + 每请求重查绑定；services 侧只按 (elder_id, business_date) 出字节
# ---------------------------------------------------------------------------


async def test_report_audio_direct_call_contract() -> None:
    """直调合同 get_report_audio → bytes | None：None=暂无摘要音频（端点映射 404）。
    token 只证身份不授内容权——解绑/过期由端点侧拒绝，本直调不做鉴权（check_playable 先例）。"""
    # 合成成功 → 真字节，供 platform 验签端点取用
    tts = RecordingTts()
    port = make_report_port(DAILY_FACTS, tts=tts, authorizer=FakeAuthorizer("bound"))
    await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_WITH_FACTS)},
    )
    audio = await port.execute(
        "get_report_audio",
        FAMILY,
        {"elder_id": ELDER_ID, "business_date": DATE_WITH_FACTS},
    )
    assert audio == b"<tts-audio>"
    # 合成失败降级 → None（文字日报仍在，音频不可取）
    failed = make_report_port(DAILY_FACTS, tts=RaisingTts(), authorizer=FakeAuthorizer("bound"))
    await failed.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_WITH_FACTS)},
    )
    assert (
        await failed.execute(
            "get_report_audio",
            FAMILY,
            {"elder_id": ELDER_ID, "business_date": DATE_WITH_FACTS},
        )
        is None
    )
    # 空日 → None
    empty = make_report_port(DAILY_FACTS, tts=RecordingTts(), authorizer=FakeAuthorizer("bound"))
    await empty.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_EMPTY)},
    )
    assert (
        await empty.execute(
            "get_report_audio", FAMILY, {"elder_id": ELDER_ID, "business_date": DATE_EMPTY}
        )
        is None
    )


async def test_report_audio_seam_matches_endpoint_consumption() -> None:
    """双侧守卫（成员1 PR#94 回签消费面）：/report-audio 端点按 `audio_bytes(elder_id, date)`
    位置参数直调，与 `execute("get_report_audio")` 面同输入同输出——签名漂移/换仓储任一侧坏即红。"""
    from companion.services.report import DailyReportRepo, ReportService
    from companion.services.repos import MediaRepo

    tts = RecordingTts()
    service = ReportService(repo=DailyReportRepo(), care=FakeCareGateway(DAILY_FACTS), tts=tts)
    await service.get_report(ELDER_ID, DATE_WITH_FACTS)
    # ① 端点消费面：PR#94 的调用模式（位置参数 + date 实参）
    direct = service.audio_bytes(ELDER_ID, DATE_WITH_FACTS)
    # ② canonical 面：DomainPort 分发
    port = ServicesPort(repo=MediaRepo(), reports=service, authorizer=FakeAuthorizer("bound"))
    via_port = await port.execute(
        "get_report_audio",
        FAMILY,
        {"elder_id": ELDER_ID, "business_date": DATE_WITH_FACTS},
    )
    assert direct == via_port == b"<tts-audio>"
    # 无音频语义两面一致（端点映射 404 的判据不因入口而异）
    empty_service = ReportService(
        repo=DailyReportRepo(), care=FakeCareGateway(DAILY_FACTS), tts=RaisingTts()
    )
    await empty_service.get_report(ELDER_ID, DATE_WITH_FACTS)
    assert empty_service.audio_bytes(ELDER_ID, DATE_WITH_FACTS) is None


# ---------------------------------------------------------------------------
# Day08 红测段：TTS real 档位——EdgeTtsAdapter（Edge-TTS 云端合成，进程内不起
# 语音模型，硬规则1 合规）+ 工厂档位切换。口径：synthesizer 可注入供测试（缺省
# 走 edge-tts 云端）；云端失败/超时/空音频一律 TtsError，由日报 _synthesize 降级
# 纯文字（不虚假完成）；缺 edge-tts 依赖时 real 档构造即拒（防 S2 式静默失效）；
# CI 只装 --extra dev，edge_tts 懒导入不进模块顶（测试注入缝不碰云端）。
# 接真零调用面改动：日报合成送入的只有脱敏摘要 + DEFAULT_VOICE_ID。
# ---------------------------------------------------------------------------

import asyncio  # noqa: E402
import importlib.util  # noqa: E402

from companion.config import Settings  # noqa: E402
from companion.infra.adapters import get_tts_adapter  # noqa: E402
from companion.infra.adapters.tts import (  # noqa: E402
    EdgeTtsAdapter,
    MockTtsAdapter,
    TtsError,
)
from companion.services.report import DEFAULT_VOICE_ID  # noqa: E402


async def test_edge_tts_adapter_returns_audio_and_passes_voice() -> None:
    """合成面：text + voice_id 原样送入云端缝，返回音频字节。"""
    seen: list[tuple[str, str]] = []

    async def synth(text: str, voice_id: str) -> bytes:
        seen.append((text, voice_id))
        return b"ID3-mp3-bytes"

    audio = await EdgeTtsAdapter(synthesizer=synth).synthesize(
        "今日有 3 条生活记录。", voice_id=DEFAULT_VOICE_ID
    )
    assert audio == b"ID3-mp3-bytes"
    assert seen == [("今日有 3 条生活记录。", DEFAULT_VOICE_ID)]


async def test_edge_tts_adapter_timeout_raises_tts_error() -> None:
    """超时口径：云端挂起 → wait_for 截断抛 TtsError（消费方降级纯文字）。"""

    async def hang(text: str, voice_id: str) -> bytes:
        await asyncio.Event().wait()
        return b""

    with pytest.raises(TtsError):
        await EdgeTtsAdapter(timeout_ms=1, synthesizer=hang).synthesize("x", voice_id="v")


async def test_edge_tts_adapter_failure_or_empty_raises_tts_error() -> None:
    """云端异常与空音频都 TtsError，不吞错、不假造音频。"""

    async def boom(text: str, voice_id: str) -> bytes:
        raise RuntimeError("edge-tts 云端不可达")

    async def blank(text: str, voice_id: str) -> bytes:
        return b""

    for bad in (boom, blank):
        with pytest.raises(TtsError):
            await EdgeTtsAdapter(synthesizer=bad).synthesize("x", voice_id="v")


def test_tts_factory_switches_mock_and_real(monkeypatch: pytest.MonkeyPatch) -> None:
    """工厂档位：mock=MockTtsAdapter、real=EdgeTtsAdapter，业务调用面零改动。

    CI 只装 --extra dev（edge-tts 不在），真实构造探测会拒——档位切换本身
    与依赖有无无关，用 find_spec 注入双向模拟，别信本地 venv 装没装。
    """
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: object())
    assert isinstance(get_tts_adapter(Settings(tts_adapter="mock")), MockTtsAdapter)
    assert isinstance(get_tts_adapter(Settings(tts_adapter="real")), EdgeTtsAdapter)


def test_tts_real_missing_dependency_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    """fail-closed 红线：real 档缺 edge-tts 依赖构造即拒（防 S2 式静默失效）。"""
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    with pytest.raises(ValueError, match="edge-tts"):
        get_tts_adapter(Settings(tts_adapter="real"))


async def test_report_synthesizes_via_edge_tts_adapter() -> None:
    """接真零调用面改动取证：日报合成直连 EdgeTtsAdapter 缝，送入脱敏摘要+默认音色。"""
    seen: list[tuple[str, str]] = []

    async def synth(text: str, voice_id: str) -> bytes:
        seen.append((text, voice_id))
        return b"ID3-mp3-bytes"

    port = make_report_port(
        DAILY_FACTS, tts=EdgeTtsAdapter(synthesizer=synth), authorizer=FakeAuthorizer("bound")
    )
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_WITH_FACTS)},
    )
    assert isinstance(report, DailyReport) and report.audio_url is not None
    assert seen == [(report.summary, DEFAULT_VOICE_ID)]


# ---------------------------------------------------------------------------
# Day08 红测段二：E20 取证（Day02 裁决排期）——旧日报音频 URL 解绑后立即失效
# 口径：token 只证身份不授内容权，/report-audio 每请求重查家属-长者绑定；
# 解绑即 403 不出字节，旧链接绝不因"曾经有权限"残留可播。
# 全链路走真实 create_app + 内存平台（memory_platform）+ 真实 ReportService。
# ---------------------------------------------------------------------------

from httpx import ASGITransport, AsyncClient  # noqa: E402

from companion.main import create_app  # noqa: E402
from companion.services.repos import MediaRepo  # noqa: E402
from companion.tests.platform_fakes import memory_platform  # noqa: E402


async def test_old_audio_url_denied_after_unbind() -> None:
    """E20 取证：家属解绑后，解绑前拿到的日报音频 URL 立即失效（403 不出字节）。

    对照组先行：绑定有效时同一 URL 可取真字节；解绑后同 URL 被每请求
    绑定重查拒绝——"token 只证身份不授内容权"落在端点行为上。
    """
    store, authorizer, platform_port = memory_platform()
    services_port = ServicesPort(
        repo=MediaRepo(),
        reports=ReportService(
            repo=DailyReportRepo(), care=FakeCareGateway(DAILY_FACTS), tts=RecordingTts()
        ),
        authorizer=authorizer,
    )
    app = create_app(
        authorizer=authorizer,
        domain_ports={"platform": platform_port, "services": services_port},
        # /report-audio 只在显式给密钥时注册（与 ReportService 同一 Settings 密钥事实源）
        stream_jwt_secret=Settings().stream_jwt_secret,
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        login_resp = await client.post(
            "/api/v1/auth/login", json={"username": "family_demo_a", "password": "teach-family"}
        )
        assert login_resp.status_code == 200, login_resp.text
        headers = {"Authorization": f"Bearer {login_resp.json()['data']['access_token']}"}
        report_resp = await client.get(
            "/api/v1/family/reports/daily",
            headers=headers,
            params={"elder_id": ELDER_ID, "business_date": DATE_WITH_FACTS.isoformat()},
        )
        assert report_resp.status_code == 200, report_resp.text
        audio_url = report_resp.json()["data"]["audio_url"]
        assert audio_url  # 有事实 + TTS 成功 → ready 带音频
        # 对照组：绑定有效时旧 URL 可取真字节
        ok = await client.get(audio_url)
        assert ok.status_code == 200, f"{ok.status_code} {ok.text}"
        assert ok.content == b"<tts-audio>"
        # 解绑（revoke_access_binding 即时生效）
        binding = await store.get_active_binding_for("family_demo_a")
        assert binding is not None
        await store.revoke_access_binding(binding["binding_id"])
        # E20 取证：同一 URL 立即 403，不因曾有权限残留可播
        denied = await client.get(audio_url)
        assert denied.status_code == 403
        error = denied.json()["error"]
        assert error["code"] == "FORBIDDEN" and error["message"] == "NO_ACTIVE_BINDING"


# ---------------------------------------------------------------------------
# Day08 空态显式用例（补，2026-12-15 验收口径拍板"必须新增才算补"）：
# 空态此前靠存量组合覆盖（validator 三键 / 样例对账 / 空日 audio 404），本段
# 补两条显式守护压住盲区——①接口级（H5 联调面）空态连 updated_at 也 null
# （"空得彻底"）且与冻结样例 family_report_empty 逐字段全等（样例即测试）；
# ②空态绝不进 TTS（无事实不合成假音频，无虚假数据红线）。
# 段内名字全部已在本文件模块级（分段导入守则自然满足，无新增导入）。
# ---------------------------------------------------------------------------


async def test_family_report_empty_day_http_three_nulls() -> None:
    """接口级空态：空日 HTTP 200，summary/updated_at/audio_url/report_version 全 null，
    与冻结样例 family_report_empty 逐字段全等——家属 H5 联调空态面取证（E19 接口证据）。"""
    import json

    _, authorizer, platform_port = memory_platform()
    services_port = ServicesPort(
        repo=MediaRepo(),
        reports=ReportService(
            repo=DailyReportRepo(), care=FakeCareGateway(DAILY_FACTS), tts=RecordingTts()
        ),
        authorizer=authorizer,
    )
    app = create_app(
        authorizer=authorizer,
        domain_ports={"platform": platform_port, "services": services_port},
        stream_jwt_secret=Settings().stream_jwt_secret,
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="https://test") as client:
        login_resp = await client.post(
            "/api/v1/auth/login", json={"username": "family_demo_a", "password": "teach-family"}
        )
        assert login_resp.status_code == 200, login_resp.text
        headers = {"Authorization": f"Bearer {login_resp.json()['data']['access_token']}"}
        resp = await client.get(
            "/api/v1/family/reports/daily",
            headers=headers,
            params={"elder_id": ELDER_ID, "business_date": DATE_EMPTY.isoformat()},
        )
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    for key in ("summary", "updated_at", "audio_url", "report_version"):
        assert data[key] is None, f"空态三无被破坏：{key}={data[key]!r}"
    samples = json.loads((FIXTURES / "http.examples.json").read_text(encoding="utf-8"))
    assert data == samples["family_report_empty"]["response"]["data"]  # 样例即测试


async def test_empty_day_never_calls_tts() -> None:
    """空态绝不进 TTS：无事实不合成假音频（无虚假数据红线），且 updated_at 也 null。"""
    tts = RecordingTts()
    port = make_report_port(DAILY_FACTS, tts=tts, authorizer=FakeAuthorizer("bound"))
    report = await port.execute(
        "get_daily_report",
        FAMILY,
        {"filters": ReportFilters(elder_id=ELDER_ID, business_date=DATE_EMPTY)},
    )
    assert isinstance(report, DailyReport)
    assert report.status == "empty"
    assert report.updated_at is None  # "空得彻底"：连生成时间都不带
    assert (report.summary, report.audio_url, report.report_version) == (None, None, None)
    assert tts.texts == []  # 空态零合成调用，绝不产生假语音
    assert (
        await port.execute(
            "get_report_audio", FAMILY, {"elder_id": ELDER_ID, "business_date": DATE_EMPTY}
        )
        is None
    )
