"""Day06 装配收口：生产 ServicesPort 工厂——main.py 只调 build_services_port，不放业务细节。

外部依赖一律可替换：TTS 走 config.tts_adapter 档位；成员 3 DailyFact 直调（Day07 接真）
缺省挂空事实实现——只报"无记录"，绝不伪造事实（红线：不写虚假完成）。
"""

from collections.abc import Mapping, Sequence
from datetime import date

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from companion.config import Settings
from companion.contracts.ports import Authorizer
from companion.infra.adapters import get_tts_adapter
from companion.infra.adapters.base import TtsAdapter
from companion.services.api import Media
from companion.services.memory import SupportGateway
from companion.services.port import ServicesPort
from companion.services.report import (
    DailyFactsGateway,
    DailyReportRepo,
    DailyReportStore,
    ReportService,
)
from companion.services.repos import (
    MediaRepo,
    PreferenceRepo,
    PreferenceStore,
    SqlDailyReportRepo,
    SqlPreferenceRepo,
)

# 授权教学素材清单（AI 生成教学模拟数据 / lic_ai_teaching_01，SHA256 基线见
# docs/development/member-05-asset-manifest.md）；与测试 ASSET_MANIFEST、public/ 磁盘
# 三方对账守卫同源（test_services_media.py 逐条过 Media DTO）。
TEACHING_MEDIA: tuple[dict[str, object], ...] = (
    {
        "media_id": "media_opera_beijing_01",
        "media_type": "opera",
        "title": "京剧·武生亮相",
        "genre": "京剧",
        "duration_seconds": 10,
        "license_ref": "lic_ai_teaching_01",
        "status": "published",
        "version": 1,
    },
    {
        "media_id": "media_opera_kunqu_01",
        "media_type": "opera",
        "title": "昆曲·水袖",
        "genre": "昆曲",
        "duration_seconds": 10,
        "license_ref": "lic_ai_teaching_01",
        "status": "published",
        "version": 1,
    },
    {
        "media_id": "media_movie_old_01",
        "media_type": "movie",
        "title": "老电影·竖屏胶片风格",
        "era": "老电影风格",
        "duration_seconds": 10,
        "license_ref": "lic_ai_teaching_01",
        "status": "published",
        "version": 1,
    },
    {
        "media_id": "media_movie_old_02",
        "media_type": "movie",
        "title": "老电影·横屏胶片风格",
        "era": "老电影风格",
        "duration_seconds": 10,
        "license_ref": "lic_ai_teaching_01",
        "status": "published",
        "version": 1,
    },
)

# media_id → public/ 下真实文件名（check_playable 的 asset_ref 约定，PR#37）
TEACHING_ASSET_FILES: dict[str, str] = {
    "media_opera_beijing_01": "01_京剧武生亮相_16x9_10s.mp4",
    "media_opera_kunqu_01": "02_昆曲水袖_9x16_10s.mp4",
    "media_movie_old_01": "03_竖屏老电影_9x16_10s.mp4",
    "media_movie_old_02": "04_横屏老电影_16x9_10s.mp4",
}


class EmptyDailyFactsGateway:
    """过渡装配：成员 3 真实 DailyFact 直调（Day07）接上前，只报"无记录"，不伪造事实。"""

    async def daily_facts(
        self, elder_id: str, business_date: date
    ) -> Sequence[Mapping[str, object]]:
        return []


def build_media_repo() -> MediaRepo:
    """生产片库：4 条已授权教学素材；真素材字节不进内存（public/ 由 /stream 文件流式读）。"""
    return MediaRepo(
        items=[Media.model_validate(raw) for raw in TEACHING_MEDIA],
        asset_refs=TEACHING_ASSET_FILES,
    )


def build_services_port(
    settings: Settings,
    *,
    authorizer: Authorizer | None = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    care: DailyFactsGateway | None = None,
    tts: TtsAdapter | None = None,
) -> ServicesPort:
    """生产 ServicesPort 装配（2026-12-11，成员1 main.py 装配收口用）。

    - 偏好/日报仓储随库形态切换：传 session_factory → SqlPreferenceRepo / SqlDailyReportRepo
      （0006 表 + 0012 facts_fingerprint 列）；否则内存版（演示/无库模式），行为同契约。
    - TTS 缺省走 `get_tts_adapter(settings)`（config.tts_adapter mock|real 档位）。
    - care 缺省挂 EmptyDailyFactsGateway：Day07 成员 3 真实 DailyFact 直调经此参数一行替换。
    - 音频字节仍留进程内存（无字节表、不建新表）：跨进程缺音频时按"补音频不升版"
      口径重合成恢复；模拟通知不进装配（Day09 接 MCP）。
    """
    preference_store: PreferenceStore = (
        SqlPreferenceRepo(factory=session_factory)
        if session_factory is not None
        else PreferenceRepo()
    )
    report_store: DailyReportStore = (
        SqlDailyReportRepo(factory=session_factory)
        if session_factory is not None
        else DailyReportRepo()
    )
    reports = ReportService(
        repo=report_store,
        care=care if care is not None else EmptyDailyFactsGateway(),
        tts=tts if tts is not None else get_tts_adapter(settings),
        settings=settings,
    )
    return ServicesPort(
        repo=build_media_repo(),
        settings=settings,
        reports=reports,
        authorizer=authorizer,
        preferences=SupportGateway(repo=preference_store),
    )
