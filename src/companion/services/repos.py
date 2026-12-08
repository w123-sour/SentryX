"""Day02 G1 内存仓储：只存本域数据，不触碰其他域的表。"""

from collections.abc import Iterable
from dataclasses import dataclass

from companion.contracts.models import Page
from companion.services.api import Media, MediaList


class MediaRepo:
    """教学片库内存仓储：检索只回 published，先过滤再计数。"""

    def __init__(self, items: Iterable[Media] = ()) -> None:
        self._items = list(items)

    def find(self, filters: MediaList) -> Page[Media]:
        published = [item for item in self._items if item.status == "published"]
        total = len(published)
        start = filters.offset
        window = published[start : start + filters.limit]
        return Page[Media](items=window, limit=filters.limit, offset=filters.offset, total=total)


@dataclass
class PreferenceRecord:
    """低敏偏好一条记录；对内保留来源与替代关系，对外只暴露五键。"""

    preference_id: str
    elder_id: str
    key: str
    value: str
    source_event_id: str
    status: str = "active"
    superseded_by: str | None = None

    def public(self) -> dict[str, object]:
        return {
            "elder_id": self.elder_id,
            "key": self.key,
            "value": self.value,
            "status": self.status,
            "source_event_id": self.source_event_id,
        }


class PreferenceRepo:
    """低敏偏好内存仓储：同 elder+key 唯一 active，同源重试幂等不重复插入。"""

    def __init__(self) -> None:
        self._records: list[PreferenceRecord] = []
        self._next_id = 1

    def remember(
        self, elder_id: str, key: str, value: str, source_event_id: str
    ) -> dict[str, object]:
        for record in self._records:
            if record.elder_id == elder_id and record.source_event_id == source_event_id:
                return record.public()
        new_id = f"pref_{self._next_id}"
        self._next_id += 1
        for record in self._records:
            if record.elder_id == elder_id and record.key == key and record.status == "active":
                record.status = "superseded"
                record.superseded_by = new_id
        self._records.append(
            PreferenceRecord(
                preference_id=new_id,
                elder_id=elder_id,
                key=key,
                value=value,
                source_event_id=source_event_id,
            )
        )
        return self._records[-1].public()

    def list_active(self, elder_id: str) -> list[dict[str, object]]:
        return [
            record.public()
            for record in self._records
            if record.elder_id == elder_id and record.status == "active"
        ]
