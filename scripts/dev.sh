#!/usr/bin/env bash
# 一条命令启动本地开发环境：起数据库 → 等库就绪 → 建表 → 起 FastAPI
set -euo pipefail

cd "$(dirname "$0")/.."

if ! docker info >/dev/null 2>&1; then
  echo "错误：Docker daemon 未运行，请先在 Windows 启动 Docker Desktop 并等待托盘图标变绿。" >&2
  exit 1
fi

docker compose up -d

echo "等待 PostgreSQL 就绪..."
until docker exec companion-pg pg_isready -U postgres -d companion >/dev/null 2>&1; do
  sleep 1
done

echo "执行数据库迁移..."
uv run alembic upgrade head

echo "启动 FastAPI：http://127.0.0.1:8000/docs"
uv run uvicorn companion.main:app --reload --port 8000
