# 一条命令启动本地开发环境（Windows / PowerShell 版，逻辑与 scripts/dev.sh 对齐）
# 用法：.\scripts\dev.ps1            起容器 + 建表 + 起 FastAPI
#       .\scripts\dev.ps1 -NoApp     只起依赖与建表，不启动 uvicorn
param(
    [switch]$NoApp
)

$ErrorActionPreference = "Continue"
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)

docker info 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "错误：Docker daemon 未运行。请先启动 Docker Desktop，等托盘图标变绿后重试。" -ForegroundColor Red
    exit 1
}

Write-Host "启动 PostgreSQL + Redis 容器..." -ForegroundColor Cyan
docker compose up -d
if ($LASTEXITCODE -ne 0) {
    Write-Host "错误：docker compose up 失败。若端口 5432/6379 被占用，在 .env 里改 PG_PORT / REDIS_PORT。" -ForegroundColor Red
    exit 1
}

Write-Host "等待 PostgreSQL 就绪..." -ForegroundColor Cyan
$ready = $false
for ($i = 0; $i -lt 120; $i++) {
    docker exec companion-pg pg_isready -U postgres -d companion 2>&1 | Out-Null
    if ($LASTEXITCODE -eq 0) {
        $ready = $true
        break
    }
    Start-Sleep -Seconds 1
}
if (-not $ready) {
    Write-Host "错误：PostgreSQL 120 秒内未就绪，检查 docker ps 与容器日志。" -ForegroundColor Red
    exit 1
}

# 选择 Python 执行器：优先 uv，其次项目自带 .venv
if (Get-Command uv -ErrorAction SilentlyContinue) {
    $exe = "uv"
    $prefix = "run"
} elseif (Test-Path -LiteralPath ".venv\Scripts\python.exe") {
    $exe = ".venv\Scripts\python.exe"
    $prefix = "-m"
} else {
    Write-Host "错误：未找到 uv 或 .venv。先执行：pip install uv; uv venv; uv sync --extra dev" -ForegroundColor Red
    exit 1
}

Write-Host "执行数据库迁移（alembic upgrade head）..." -ForegroundColor Cyan
& $exe $prefix alembic upgrade head
if ($LASTEXITCODE -ne 0) {
    Write-Host "错误：迁移失败。确认 .env 的 DATABASE_URL 与容器端口一致。" -ForegroundColor Red
    exit 1
}

if ($NoApp) {
    Write-Host "依赖已就绪，未启动应用（-NoApp）。" -ForegroundColor Green
    exit 0
}

Write-Host "启动 FastAPI：http://127.0.0.1:8000/docs" -ForegroundColor Green
if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv run uvicorn companion.main:app --reload --port 8000
} elseif (Test-Path -LiteralPath ".venv\Scripts\uvicorn.exe") {
    & ".venv\Scripts\uvicorn.exe" companion.main:app --reload --port 8000
} else {
    Write-Host "错误：未找到 uvicorn，先完成 uv sync --extra dev。" -ForegroundColor Red
    exit 1
}
