"""教学种子入库脚本：把固定种子灌进 settings.database_url 指向的真库。

运行顺序：docker compose up -d db → uv run --extra dev python scripts/seed_teaching.py
→ 起 companion。幂等：按主键 merge，重跑不产生重复行；只打印行数，不打印密码/token。
"""

# ★ 以 # ★ 开头的行是小呆加的讲解注释，照敲时可删，不影响运行。

from __future__ import annotations

import asyncio

from sqlalchemy import func, select

from companion.config import get_settings
from companion.domain.models import (
    AccessBinding,
    Device,
    DeviceBinding,
    DeviceRegistration,
    Elder,
    Persona,
    PlatformAccount,
    Room,
)
from companion.infra.db import create_engine, create_session_factory
from companion.platform.seed import seed_sql


async def main() -> None:
    settings = get_settings()
    engine = create_engine(settings)
    factory = create_session_factory(engine)
    await seed_sql(factory)
    async with factory() as session:
        for model in (
            Room,
            Elder,
            Device,
            DeviceBinding,
            Persona,
            PlatformAccount,
            DeviceRegistration,
            AccessBinding,
        ):
            count = (await session.execute(select(func.count()).select_from(model))).scalar_one()
            print(f"{model.__tablename__}: {count}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
