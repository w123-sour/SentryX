"""回退守卫取证：打印 0004 / 0007 / 0015 downgrade 前必须为 0 的计数。

0004 回退要把四个旧列恢复 NOT NULL：devices.room_id / devices.device_jwt /
elders.name / personas.name 任一存在 NULL 就会失败。
0007 回退要删 rooms.status：存在 inactive 房间意味着回退会丢停用状态。
0015 回退要把 work_orders.elder_id 恢复 NOT NULL：存在无主工单就会失败。
本脚本只读不写，供 Day03 / Day09 回退演练前留证。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import asyncio

from sqlalchemy import text

from companion.config import get_settings
from companion.infra.db import create_engine

_GUARDS = (
    ("0004 devices.room_id NULL", "select count(*) from devices where room_id is null"),
    ("0004 devices.device_jwt NULL", "select count(*) from devices where device_jwt is null"),
    ("0004 elders.name NULL", "select count(*) from elders where name is null"),
    ("0004 personas.name NULL", "select count(*) from personas where name is null"),
    ("0007 rooms inactive", "select count(*) from rooms where status = 'inactive'"),
    ("0015 work_orders no elder", "select count(*) from work_orders where elder_id is null"),
)


async def main() -> None:
    engine = create_engine(get_settings())
    async with engine.connect() as conn:
        for label, sql in _GUARDS:
            count = (await conn.execute(text(sql))).scalar_one()
            print(f"{label}: {count}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
