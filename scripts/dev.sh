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

# 选择 Python 执行器：优先 uv，其次项目自带 .venv，最后报清晰错误
PY_RUN="${PY_RUN:-}"
if [ -z "$PY_RUN" ]; then
  if command -v uv >/dev/null 2>&1; then
    PY_RUN="uv run"
  elif [ -x ".venv/Scripts/python.exe" ]; then
    # Windows 创建的 .venv，在 WSL 里也能直接调 .exe
    PY_RUN=".venv/Scripts/python.exe -m"
  elif [ -x ".venv/bin/python" ]; then
    PY_RUN=".venv/bin/python -m"
  else
    echo "错误：未找到 uv 或 .venv 虚拟环境。请先在 Windows 执行：" >&2
    echo "  pip install uv && uv venv && uv sync" >&2
    exit 1
  fi
fi

echo "执行数据库迁移（通过 ${PY_RUN} alembic）..."
${PY_RUN} alembic upgrade head

echo "启动 FastAPI：http://127.0.0.1:8000/docs"
# uvicorn 不走 -m，直接用可执行脚本
if command -v uv >/dev/null 2>&1; then
  uv run uvicorn companion.main:app --reload --port 8000
elif [ -x ".venv/Scripts/uvicorn.exe" ]; then
  .venv/Scripts/uvicorn.exe companion.main:app --reload --port 8000
elif [ -x ".venv/bin/uvicorn" ]; then
  .venv/bin/uvicorn companion.main:app --reload --port 8000
else
  echo "错误：未找到 uvicorn。请先完成依赖安装。" >&2
  exit 1
fi
