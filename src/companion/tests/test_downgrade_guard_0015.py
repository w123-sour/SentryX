"""0015 downgrade 无主工单守卫单测：不依赖真库，用假 conn 验证拒绝/放行。

守卫逻辑抽在迁移模块的 assert_no_unassigned()，这里从文件加载后直接喂假连接。
回滚要把 elder_id 恢复 NOT NULL，存在无主工单（elder_id IS NULL）必须拒绝。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
MIGRATION = ROOT / "migrations" / "versions" / "0015_work_order_unassigned_help.py"


@pytest.fixture(scope="module")
def migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("m0015_guard", MIGRATION)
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
    """按预设返回 work_orders.elder_id 的 NULL 计数。"""

    def __init__(self, null_count: int) -> None:
        self._null_count = null_count
        self.queries: list[str] = []

    def execute(self, sql: Any) -> _Scalar:
        self.queries.append(str(sql))
        return _Scalar(self._null_count)


def test_guard_passes_when_no_unassigned(migration: ModuleType) -> None:
    conn = _FakeConn(0)
    migration.assert_no_unassigned(conn)
    assert len(conn.queries) == 1
    assert "work_orders" in conn.queries[0] and "elder_id IS NULL" in conn.queries[0]


def test_guard_blocks_with_unassigned_count(migration: ModuleType) -> None:
    conn = _FakeConn(7)
    with pytest.raises(RuntimeError, match=r"work_orders\.elder_id has 7 NULL rows"):
        migration.assert_no_unassigned(conn)
