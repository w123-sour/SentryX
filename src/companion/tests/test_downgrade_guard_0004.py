"""0004 downgrade NULL 守卫单测：不依赖真库，用假 conn 验证拒绝/放行。

守卫逻辑抽在迁移模块的 assert_no_nulls()，这里从文件加载后直接喂假连接。
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
MIGRATION = ROOT / "migrations" / "versions" / "0004_platform_legacy_relax.py"


@pytest.fixture(scope="module")
def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("m0004_guard", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Scalar:
    def __init__(self, value: int) -> None:
        self._value = value

    def scalar_one(self) -> int:
        return self._value


class _FakeConn:
    """按 SQL 里的表名.列名返回预设 NULL 计数。"""

    def __init__(self, counts: dict[str, int]) -> None:
        self._counts = counts
        self.queries: list[str] = []

    def execute(self, sql: Any) -> _Scalar:
        text = str(sql)
        self.queries.append(text)
        for key, value in self._counts.items():
            if f"FROM {key.split('.')[0]} " in text and f"{key.split('.')[1]} IS NULL" in text:
                return _Scalar(value)
        return _Scalar(0)


def test_guard_passes_when_no_nulls(migration: ModuleType) -> None:
    conn = _FakeConn({})
    migration.assert_no_nulls(conn)  # type: ignore[attr-defined]
    assert len(conn.queries) == 4  # 四列都查过


@pytest.mark.parametrize(
    "table_column",
    ["devices.room_id", "devices.device_jwt", "elders.name", "personas.name"],
)
def test_guard_blocks_with_null_count(migration: ModuleType, table_column: str) -> None:
    conn = _FakeConn({table_column: 7})
    with pytest.raises(RuntimeError, match=rf"{table_column} has 7 NULL rows"):
        migration.assert_no_nulls(conn)  # type: ignore[attr-defined]


def test_guard_reports_first_offender(migration: ModuleType) -> None:
    """多列同时有 NULL 时报第一个，错误信息带表名和数量，不吞。"""
    conn = _FakeConn({"elders.name": 3, "personas.name": 5})
    with pytest.raises(RuntimeError, match=re.escape("elders.name has 3 NULL rows")):
        migration.assert_no_nulls(conn)  # type: ignore[attr-defined]
