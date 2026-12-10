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

# 可选段：声纹服务 8766（VOICEPRINT_INTERNAL_TOKEN 为空则整体跳过，声纹关闭、主链路不变）
# dev.sh 目前不代起 8765 信令；8766 同理只在配置齐全时按需拉起，起不来只降级 generic
VOICEPRINT_PORT="${VOICEPRINT_PORT:-8766}"
read_env() {
  # 只取单个键，去掉 Windows CRLF 的 \r，避免 token 被污染（不整文件 source）
  grep -E "^[[:space:]]*$1[[:space:]]*=" .env 2>/dev/null | tail -n 1 |
    sed -E 's/^[^=]*=[[:space:]]*//' | tr -d '\r'
}
if [ -f .env ]; then
  VOICEPRINT_INTERNAL_TOKEN="${VOICEPRINT_INTERNAL_TOKEN:-$(read_env VOICEPRINT_INTERNAL_TOKEN)}"
fi
if [ -z "${VOICEPRINT_INTERNAL_TOKEN:-}" ]; then
  echo "声纹段跳过：VOICEPRINT_INTERNAL_TOKEN 为空（声纹关闭，双人间保持 generic）。"
elif curl -fsS "http://127.0.0.1:${VOICEPRINT_PORT}/health" >/dev/null 2>&1; then
  echo "端口 ${VOICEPRINT_PORT} 已有声纹服务在监听，复用。"
else
  echo "启动声纹服务（${VOICEPRINT_PORT}）..."
  # CAMPPlus 权重：.env 没写就按 .cache/audio-models → .cache/models → var/models 找；
  # 都找不到才按 scripts/fetch_speech_models.py 里写死的 URL + sha256 下载（地址不读台账）。
  # 下载失败/哈希不符只回落 fixed，不阻断服务（只验链路、不能识人）。
  VP_MODEL="${VOICEPRINT_MODEL_PATH:-$(read_env VOICEPRINT_MODEL_PATH)}"
  if [ -z "${VP_MODEL}" ]; then
    for _root in .cache/audio-models/campplus .cache/audio-models .cache/models var/models; do
      [ -d "${_root}" ] || continue
      VP_MODEL="$(ls "${_root}"/*campplus*.onnx 2>/dev/null | head -n 1)"
      [ -n "${VP_MODEL}" ] && break
    done
  fi
  if [ -z "${VP_MODEL}" ]; then
    echo "CAMPPlus 权重缺失，按固定哈希下载（.cache/audio-models/campplus）..."
    ${PY_RUN} scripts/fetch_speech_models.py --what speaker || echo "警告：权重获取失败，回落 fixed。"
    for _root in .cache/audio-models/campplus .cache/audio-models; do
      [ -d "${_root}" ] || continue
      VP_MODEL="$(ls "${_root}"/*campplus*.onnx 2>/dev/null | head -n 1)"
      [ -n "${VP_MODEL}" ] && break
    done
  fi
  VP_MODEL_FLAG=""
  if [ -n "${VP_MODEL}" ]; then
    echo "声纹后端：CAMPPlus（${VP_MODEL}）"
    VP_MODEL_FLAG="--model ${VP_MODEL}"
  else
    echo "声纹后端：fixed（未找到 campplus onnx，只验链路、不能识人）"
  fi
  if ! ${PY_RUN} -c "import sherpa_onnx" >/dev/null 2>&1; then
    echo "提示：未安装 sherpa-onnx，CAMPPlus 起不来，先跑 uv sync --extra audio --extra dev。" >&2
  fi
  ${PY_RUN} scripts/voiceprint_service.py --host 127.0.0.1 --port "${VOICEPRINT_PORT}" \
    --token "${VOICEPRINT_INTERNAL_TOKEN}" ${VP_MODEL_FLAG} &
  for _ in $(seq 1 30); do
    sleep 1
    if curl -fsS "http://127.0.0.1:${VOICEPRINT_PORT}/health" >/dev/null 2>&1; then
      echo "声纹服务 READY（${VOICEPRINT_PORT}）。"
      break
    fi
  done
fi

echo "启动 FastAPI：127.0.0.1:8000/docs（协议由 .env 的 TLS_CERTFILE/TLS_KEYFILE 决定）"
# 走 companion console script → main.py::run()，TLS 与 Origin 配置在单一入口读取（Day05）
if command -v uv >/dev/null 2>&1; then
  uv run companion
elif [ -x ".venv/Scripts/companion.exe" ]; then
  .venv/Scripts/companion.exe
elif [ -x ".venv/bin/companion" ]; then
  .venv/bin/companion
else
  echo "错误：未找到 companion 命令。请先完成依赖安装。" >&2
  exit 1
fi
