"""戏曲/影视片库 mock：20 条教学模拟样例，不爬取版权内容。"""

from __future__ import annotations

import logging
from typing import Any

from companion.infra.adapters.base import MediaAdapter

logger = logging.getLogger(__name__)


SAMPLE_LIBRARY: list[dict[str, Any]] = [
    {
        "media_id": "op-001",
        "type": "opera",
        "title": "越剧《红楼梦》选段",
        "genre": "越剧",
        "era": "1960s",
        "artist": "徐玉兰",
        "duration": 720,
    },
    {
        "media_id": "op-002",
        "type": "opera",
        "title": "越剧《梁山伯与祝英台》",
        "genre": "越剧",
        "era": "1950s",
        "artist": "袁雪芬",
        "duration": 900,
    },
    {
        "media_id": "op-003",
        "type": "opera",
        "title": "黄梅戏《天仙配》",
        "genre": "黄梅戏",
        "era": "1950s",
        "artist": "严凤英",
        "duration": 840,
    },
    {
        "media_id": "op-004",
        "type": "opera",
        "title": "京剧《霸王别姬》",
        "genre": "京剧",
        "era": "1950s",
        "artist": "梅兰芳",
        "duration": 660,
    },
    {
        "media_id": "op-005",
        "type": "opera",
        "title": "豫剧《花木兰》",
        "genre": "豫剧",
        "era": "1950s",
        "artist": "常香玉",
        "duration": 780,
    },
    {
        "media_id": "op-006",
        "type": "opera",
        "title": "评剧《刘巧儿》",
        "genre": "评剧",
        "era": "1950s",
        "artist": "新凤霞",
        "duration": 700,
    },
    {
        "media_id": "op-007",
        "type": "opera",
        "title": "昆曲《牡丹亭》",
        "genre": "昆曲",
        "era": "1960s",
        "artist": "俞振飞",
        "duration": 960,
    },
    {
        "media_id": "op-008",
        "type": "opera",
        "title": "越剧《西厢记》",
        "genre": "越剧",
        "era": "1960s",
        "artist": "徐玉兰",
        "duration": 810,
    },
    {
        "media_id": "op-009",
        "type": "opera",
        "title": "沪剧《罗汉钱》",
        "genre": "沪剧",
        "era": "1950s",
        "artist": "丁是娥",
        "duration": 690,
    },
    {
        "media_id": "op-010",
        "type": "opera",
        "title": "川剧《变脸》",
        "genre": "川剧",
        "era": "1980s",
        "artist": "彭登华",
        "duration": 600,
    },
    {
        "media_id": "mo-001",
        "type": "movie",
        "title": "《地道战》",
        "genre": "战争",
        "era": "1960s",
        "artist": "任旭东",
        "duration": 5700,
    },
    {
        "media_id": "mo-002",
        "type": "movie",
        "title": "《地雷战》",
        "genre": "战争",
        "era": "1960s",
        "artist": "徐一行",
        "duration": 5400,
    },
    {
        "media_id": "mo-003",
        "type": "movie",
        "title": "《小兵张嘎》",
        "genre": "战争",
        "era": "1960s",
        "artist": "崔嵬",
        "duration": 5100,
    },
    {
        "media_id": "mo-004",
        "type": "movie",
        "title": "《闪闪的红星》",
        "genre": "战争",
        "era": "1970s",
        "artist": "李俊",
        "duration": 4800,
    },
    {
        "media_id": "mo-005",
        "type": "movie",
        "title": "《城南旧事》",
        "genre": "剧情",
        "era": "1980s",
        "artist": "吴贻弓",
        "duration": 5100,
    },
    {
        "media_id": "mo-006",
        "type": "movie",
        "title": "《骆驼祥子》",
        "genre": "剧情",
        "era": "1980s",
        "artist": "凌子风",
        "duration": 5400,
    },
    {
        "media_id": "mo-007",
        "type": "movie",
        "title": "《early 新中国》纪录短片",
        "genre": "纪录",
        "era": "1950s",
        "artist": "教学模拟",
        "duration": 1200,
    },
    {
        "media_id": "mo-008",
        "type": "movie",
        "title": "《祖国山河》风景片",
        "genre": "纪录",
        "era": "1980s",
        "artist": "教学模拟",
        "duration": 1500,
    },
    {
        "media_id": "mo-009",
        "type": "movie",
        "title": "《老街往事》",
        "genre": "剧情",
        "era": "1990s",
        "artist": "教学模拟",
        "duration": 4500,
    },
    {
        "media_id": "mo-010",
        "type": "movie",
        "title": "《戏曲艺术》纪录片",
        "genre": "纪录",
        "era": "1990s",
        "artist": "教学模拟",
        "duration": 1800,
    },
]


class MockMediaAdapter(MediaAdapter):
    def search(
        self,
        *,
        media_type: str,
        genre: str | None = None,
        era: str | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        logger.info("MOCK 片库检索 type=%s genre=%s era=%s", media_type, genre, era)
        rows = [row for row in SAMPLE_LIBRARY if row["type"] == media_type]
        if genre:
            rows = [row for row in rows if row["genre"] == genre]
        if era:
            rows = [row for row in rows if row["era"] == era]
        return rows[:limit]
