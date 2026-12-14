"""语音点播联动守护：对话域下发的 media_id 必须能在 services 片库真实播放。

2026-12 语音点播断链根因：dialogue 静态目录写的是教学 Fake ID，services 片库
（TEACHING_MEDIA + public/ 资产）里不存在，pad 播放器只能提示“暂时播不了”。
本文件把两侧钉在一起，任何一侧改 ID 都会红。
"""

from __future__ import annotations

import pytest

from companion.dialogue.tools import StaticMediaCatalog
from companion.services.defaults import TEACHING_MEDIA, build_media_repo


@pytest.mark.parametrize(
    ("text", "expected_id"),
    (
        ("我想听京剧", "media_opera_beijing_01"),
        ("来段昆曲", "media_opera_kunqu_01"),
        ("我想看电影", "media_movie_old_01"),
        ("放首歌吧", "media_opera_beijing_01"),
    ),
)
async def test_catalog_ids_are_real_and_playable(text: str, expected_id: str) -> None:
    choice = await StaticMediaCatalog().resolve(text)
    assert choice is not None
    assert choice.media_id == expected_id
    assert choice.media_id in {item["media_id"] for item in TEACHING_MEDIA}
    assert build_media_repo().check_playable(choice.media_id) is not None


async def test_unavailable_genre_returns_no_choice() -> None:
    """越剧/黄梅戏无素材：返回 None 让规则层诚实澄清，不得映射到别的剧种。"""
    catalog = StaticMediaCatalog()
    assert await catalog.resolve("我想听越剧") is None
    assert await catalog.resolve("来段黄梅戏") is None
