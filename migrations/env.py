"""Alembic 异步迁移环境：从 companion.config 读取数据库 URL。"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig
from typing import cast

from alembic import context
from sqlalchemy import Connection, pool, text
from sqlalchemy.ext.asyncio import async_engine_from_config

from companion.config import get_settings
from companion.domain.models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

config.set_main_option("sqlalchemy.url", get_settings().database_url)
target_metadata = Base.metadata

# ★ alembic 默认 version_num 只有 VARCHAR(32)，0005 的 34 字符 revision ID 盖不进去。
#   在线跑迁移前幂等扩宽到 64：新库直接建宽表、存量 32 宽表 ALTER 放宽，重复执行无副作用。
#   只碰 alembic 自己的记账表，不碰业务 schema，也不回改任何已应用迁移。
_VERSION_TABLE_DDL = (
    "CREATE TABLE IF NOT EXISTS alembic_version "
    "(version_num VARCHAR(64) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num))"
)
_VERSION_WIDEN_DDL = "ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(64)"


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: object) -> None:
    conn = cast(Connection, connection)
    conn.execute(text(_VERSION_TABLE_DDL))
    conn.execute(text(_VERSION_WIDEN_DDL))
    conn.commit()
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
