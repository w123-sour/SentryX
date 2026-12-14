"""Day07 G3 红测：接真实依赖，验证最小链路（说明书口径：本日的"红"=真实接入后的差异）。

1. 真实 DailyFact 形状对账：成员3 SqlDailyFactsGateway 的返回穿我方夹具守卫
   （四键封闭 / kind 枚举 / occurred_at UTC-Z），并经我方 ReportService 复跑
   两组日期语义（有事实→ready、空日→empty 三无）——只经 daily_facts 直调合同，
   不读对端 ORM/数据库。
2. E18 坏片源：素材读取失败 → 明确失败可重试 + 同类可换片，绝不假成功。

E16/E19 最小链路已有双侧覆盖（真库+真 Authorizer：test_care_daily_facts.py
test_database_lifespan_...；我方：test_services_memory / test_services_report），
本日以演示清单确认（docs/acceptance/day07-services-link.md），不重复建测试。
"""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest

from companion.care.daily_facts import SqlDailyFactsGateway
from companion.services.report import DailyReportRepo, ReportService, build_summary
from companion.tests.test_care_daily_facts import confirm
from companion.tests.test_care_day05_postgres import START, care_database
from companion.tests.test_services_report import FACT_FIELDS, FACT_KINDS

needs_db = pytest.mark.skipif(
    not os.getenv("TEST_DATABASE_URL"),
    reason="TEST_DATABASE_URL 未配置，跳过真库校验",
)


@needs_db
async def test_real_daily_facts_shape_and_report_rerun() -> None:
    """真实事实源对账：形状守卫穿真实返回，两组日期语义经我方服务复跑（消费侧合同对账）。

    运行模式=真实（成员3 SqlDailyFactsGateway + 真库 care 表）。
    """
    async with care_database() as db:
        sessions, elder, _ = db
        gateway = SqlDailyFactsGateway(sessions)
        service = ReportService(repo=DailyReportRepo(), care=gateway)

        # 组一（对应 DATE_EMPTY 语义）：尚无任何记录 → 空事实 → empty 三无
        empty = await service.get_report(elder, START.date())
        assert empty.status == "empty"
        assert (empty.summary, empty.audio_url, empty.report_version) == (None, None, None)
        assert await gateway.daily_facts(elder, START.date()) == []

        # 组二（对应 DATE_WITH_FACTS 语义）：用药确认 + 健康自报 → 有事实
        await confirm(db, "confirmed", "taken", START + timedelta(minutes=1))
        facts = await gateway.daily_facts(elder, START.date())
        assert facts, "真实确认后 daily_facts 必须返回事实"
        # 同一套夹具守卫穿真实返回：四键封闭 / kind 枚举 / occurred_at 带时区且 UTC-Z
        for fact in facts:
            assert set(fact) == FACT_FIELDS
            assert fact["kind"] in FACT_KINDS
            occurred = datetime.fromisoformat(str(fact["occurred_at"]).replace("Z", "+00:00"))
            assert occurred.utcoffset() is not None
            assert occurred.astimezone(UTC).isoformat().endswith("+00:00")
        # 消费面与产出面逐字对账：摘要=对真实返回跑 build_summary 的产物
        report = await service.get_report(elder, START.date())
        assert report.status == "ready" and report.report_version == 1
        assert report.summary == build_summary(facts)


async def test_e18_bad_asset_fails_loud_and_swappable() -> None:
    """E18 坏片源：读取失败明确报错可重试、同类可换片，绝不写虚假完成。

    运行模式=Mock（内存仓储 + 小字节夹具）；真素材坏片源演示见
    ASSET_MANIFEST 三方对账守卫（文件改名/移走即红）。
    """
    from fastapi import Response

    from companion.contracts.ports import AuthContext
    from companion.platform.http import ContractError
    from companion.services.api import Media, MediaList, OutputFormat
    from companion.services.port import ServicesPort
    from companion.services.repos import MediaRepo

    good = Media.model_validate(
        {
            "media_id": "media_opera_good",
            "media_type": "opera",
            "title": "越剧·好片",
            "genre": "越剧",
            "duration_seconds": 10,
            "license_ref": "lic_ai_teaching_01",
            "status": "published",
            "version": 1,
        }
    )
    bad = Media.model_validate(
        {
            "media_id": "media_opera_bad",
            "media_type": "opera",
            "title": "越剧·坏片源",
            "genre": "越剧",
            "duration_seconds": 10,
            "license_ref": "lic_ai_teaching_01",
            "status": "published",
            "version": 1,
        }
    )
    repo = MediaRepo(
        items=[good, bad],
        assets={"media_opera_good": b"<good-bytes>"},
        asset_refs={"media_opera_good": "good.wav", "media_opera_bad": "missing.wav"},
    )
    port = ServicesPort(repo=repo)
    device = AuthContext(
        actor_id="pad_demo_01",
        role="device",
        device_id="pad_demo_01",
        elder_id="elder_demo_a",
        identity_mode="verified",
    )

    # 坏片源绝不假成功：check_playable 不冒充可播（资产缺失=不可播）
    assert repo.check_playable("media_opera_bad") is None
    # 读取失败明确报错（可重试语义=错误稳定、修复后恢复）
    for _ in range(2):  # 重试仍是同一明确错误，不是随机失败
        with pytest.raises(ContractError) as failure:
            await port.execute(
                "get_playback",
                device,
                {
                    "media_id": "media_opera_bad",
                    "filters": OutputFormat(format="audio"),
                },
            )
        assert failure.value.status_code == 404 and failure.value.code == "NOT_FOUND"
    # 换片有路：检索按冻结合同只滤"发布+授权"（可含坏片），换片=试播可播者
    from companion.contracts.models import Page

    page = await port.execute("search_media", device, {"filters": MediaList(media_type="opera")})
    assert isinstance(page, Page)
    assert {item.media_id for item in page.items} == {"media_opera_good", "media_opera_bad"}
    swappable = [item.media_id for item in page.items if repo.check_playable(item.media_id)]
    assert swappable == ["media_opera_good"]  # 坏片被 check_playable 挡下，换片直达好片
    audio = await port.execute(
        "get_playback",
        device,
        {"media_id": "media_opera_good", "filters": OutputFormat(format="audio")},
    )
    assert isinstance(audio, Response) and audio.body == b"<good-bytes>"
    # 修复坏片源后重试成功（可恢复）：资产就位后重新装配即恢复可播
    fixed_repo = MediaRepo(
        items=[good, bad],
        assets={"media_opera_good": b"<good-bytes>", "media_opera_bad": b"<fixed-bytes>"},
        asset_refs={"media_opera_good": "good.wav", "media_opera_bad": "fixed.wav"},
    )
    recovered = await ServicesPort(repo=fixed_repo).execute(
        "get_playback",
        device,
        {"media_id": "media_opera_bad", "filters": OutputFormat(format="audio")},
    )
    assert isinstance(recovered, Response) and recovered.body == b"<fixed-bytes>"
