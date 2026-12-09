# 一条命令启动本地开发环境（Windows / PowerShell 版，逻辑与 scripts/dev.sh 对齐）
# 三段分工：① FunASR 容器（本 Compose）② 信令/语音上游 8765（外部服务，本脚本不启动）③ companion
# 用法：.\scripts\dev.ps1            起依赖 + FunASR + 建表 + 起 FastAPI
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
docker compose up -d db redis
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

# ── 段① FunASR（10096）：复用现成容器；端口空闲才由 Compose 拉起路线 A 镜像 ──
$funasrPort = if ($env:FUNASR_PORT) { [int]$env:FUNASR_PORT } else { 10096 }
$own = docker ps --filter 'name=sentryx-funasr' --filter 'status=running' -q
$listener = Get-NetTCPConnection -LocalPort $funasrPort -State Listen -ErrorAction SilentlyContinue
if (-not $own -and $listener) {
    Write-Host "端口 $funasrPort 已有 FunASR（课堂容器），复用，不另起容器。" -ForegroundColor Yellow
} elseif (-not $own) {
    Write-Host "启动 FunASR（路线 A 镜像）..." -ForegroundColor Cyan
    docker compose up -d funasr
    if ($LASTEXITCODE -ne 0) {
        Write-Host "错误：compose up funasr 失败，查看 docker compose logs funasr。" -ForegroundColor Red
        exit 1
    }
}

# L3 就绪门禁：探针收到非空转写才算就绪，不把“容器起了”当成功
Write-Host "等待 FunASR L3 就绪（最长 180s）..." -ForegroundColor Cyan
$probeArgs = @(
    'scripts/voice_l3_probe.py',
    '--url', "wss://127.0.0.1:$funasrPort",
    '--insecure', '--realtime', '--expect-text', '欢迎大家'
)
$l3 = $false
$deadline = (Get-Date).AddSeconds(180)
while ((Get-Date) -lt $deadline) {
    if ($exe -eq 'uv') { & uv run python @probeArgs 2>&1 | Out-Null }
    else { & $exe @probeArgs 2>&1 | Out-Null }
    if ($LASTEXITCODE -eq 0) {
        $l3 = $true
        break
    }
    Start-Sleep -Seconds 5
}
if (-not $l3) {
    Write-Host "错误：180 秒内 L3 未通过，查看 docker compose logs funasr。" -ForegroundColor Red
    exit 1
}
Write-Host "FunASR L3 READY。" -ForegroundColor Green
# 段② 信令上游 8765 为外部服务：部署阶段提供并在 README 登记地址/执行人/时间，本脚本不启动。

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