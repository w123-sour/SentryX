# 一条命令启动本地开发环境（Windows / PowerShell 版，逻辑与 scripts/dev.sh 对齐）
# 三段分工：① FunASR 容器（本 Compose）② 自建信令 8765（成员 4 voice_signaling_service.py）③ companion
# 启动前自动自检：缺 .env 就生成并随机 SECRET_KEY、缺语音变量就补全、缺 dev/tts 依赖就 uv sync、缺 dist 就构建
# 用法：.\scripts\dev.ps1            起依赖 + FunASR + 自建信令 + 建表 + 起 FastAPI
#       .\scripts\dev.ps1 -NoApp     只起依赖与信令与建表，不启动 uvicorn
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

function Write-Utf8NoBom([string]$path, [string]$text) {
    [System.IO.File]::WriteAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))
}
function Append-Utf8NoBom([string]$path, [string]$text) {
    [System.IO.File]::AppendAllText($path, $text, (New-Object System.Text.UTF8Encoding($false)))
}

# 读 .env 里的单值（声纹段用它取 token / 伪名密钥；缺键返回空串）
function Get-EnvValue([string]$key) {
    # 只用行内空白：\s 会吞掉换行，把空值键下一行的注释当成值（如 VOICEPRINT_MODEL_PATH=）
    # \r?$ 兼容 CRLF 行尾：(?m)$ 只认 \n，不带 \r? 时 CRLF 行全部读空（bug 教训：声纹段被误跳过）
    $match = [regex]::Match($envText, "(?m)^[ \t]*$key[ \t]*=[ \t]*([^\r\n]*)\r?$")
    if ($match.Success) { return $match.Groups[1].Value.Trim() }
    return ""
}

# 解释器调用前缀：uv 需要 “run python”，.venv 直接是 python.exe
$pyArgs = if ($exe -eq 'uv') { @('run', 'python') } else { @() }

# 从 docker-compose.yml 读取某个服务登记的镜像地址（成员 1 维护的下载来源）
function Get-ComposeServiceImage([string]$service) {
    $inService = $false
    foreach ($line in Get-Content -LiteralPath "docker-compose.yml") {
        if ($line -match "^  ${service}:\s*$") { $inService = $true; continue }
        if ($inService -and $line -match "^  \S+:\s*$") { break }
        if ($inService -and $line -match "^\s+image:\s*(.+?)\s*$") { return $Matches[1] }
    }
    return ""
}

# ── 段0 环境自检：缺 .env 自动生成，缺语音变量自动补全 ──
# 目标：新同学 clone 后直接一条命令可跑，不需要手工抄模板、改密钥
if (-not (Test-Path -LiteralPath ".env")) {
    Copy-Item -LiteralPath ".env.example" -Destination ".env"
    $secret = & $exe @pyArgs -c "import secrets;print(secrets.token_urlsafe(48))" 2>$null
    if ($secret) {
        $text = [System.IO.File]::ReadAllText((Resolve-Path ".env"))
        $text = [regex]::Replace($text, "(?m)^SECRET_KEY=.*$", "SECRET_KEY=$secret")
        Write-Utf8NoBom (Resolve-Path ".env") $text
    }
    Write-Host "已从 .env.example 生成 .env，并随机生成 SECRET_KEY。" -ForegroundColor Yellow
}

$requiredKeys = [ordered]@{
    'SPEECH_SIGNALING_URL'       = 'wss://127.0.0.1:8765/ws'
    'SPEECH_INTERNAL_TOKEN'      = 'dev-token'
    'SPEECH_AGENT_UID'           = 'agent001'
    'SIGNALING_ORIGINS'          = 'http://127.0.0.1:8000'
    # 声纹段：缺这三项时旧 .env 不会自动补，声纹类联调会静默保持 generic
    'VOICEPRINT_BASE_URL'        = 'http://127.0.0.1:8766'
    'VOICEPRINT_INTERNAL_TOKEN'  = 'dev-voiceprint-token'
    'VOICEPRINT_REF_SECRET'      = 'dev-voiceprint-ref-secret'
}
$envPath = (Resolve-Path ".env").Path
$envText = [System.IO.File]::ReadAllText($envPath)
$missingKeys = @()
foreach ($key in $requiredKeys.Keys) {
    if ($envText -notmatch "(?m)^\s*$key\s*=") {
        $missingKeys += "$key=$($requiredKeys[$key])"
    }
}
if ($missingKeys.Count -gt 0) {
    Append-Utf8NoBom $envPath ("`r`n# dev.ps1 自动补全：旧版 .env 缺少语音配置`r`n" + ($missingKeys -join "`r`n") + "`r`n")
    Write-Host "已向 .env 自动补全语音配置 $($missingKeys.Count) 项。" -ForegroundColor Yellow
    # 刚补过键，重读一次，后面取声纹配置才拿得到新值
    $envText = [System.IO.File]::ReadAllText($envPath)
}

# ── 段0.1 大模型（S2）自检：只提示，不阻断 ──
# 未配置时 companion 走 UnavailableS2 兜底话术，服务能跑但没有真实回复
$s2Provider = Get-EnvValue 'S2_PROVIDER'
$s2Key = Get-EnvValue 'S2_API_KEY'
$s2Base = Get-EnvValue 'S2_BASE_URL'
$s2Model = Get-EnvValue 'S2_MODEL'
if (-not $s2Provider -or -not $s2Key -or -not $s2Base -or -not $s2Model) {
    Write-Host "提示：未配置大模型（S2_PROVIDER/S2_API_KEY/S2_BASE_URL/S2_MODEL 有空项），复杂对话将返回兜底话术。" -ForegroundColor Yellow
    Write-Host "      配置方法见 docs/QUICKSTART.md「大模型（System Two）配置」；Key 不要提交。" -ForegroundColor Yellow
}

# ── 段0.2 声纹配置：8765 用它调 8766，companion 用它派生伪名，二者必须同源 ──
# 8765/8766 的默认值从 os.getenv 读，所以必须导出到环境，光读进局部变量不够
$voiceprintPort = if ($env:VOICEPRINT_PORT) { [int]$env:VOICEPRINT_PORT } else { 8766 }
$voiceprintToken = Get-EnvValue 'VOICEPRINT_INTERNAL_TOKEN'
$voiceprintRefSecret = Get-EnvValue 'VOICEPRINT_REF_SECRET'
$voiceprintBaseUrl = Get-EnvValue 'VOICEPRINT_BASE_URL'
if (-not $voiceprintBaseUrl) { $voiceprintBaseUrl = "http://127.0.0.1:$voiceprintPort" }
$env:VOICEPRINT_BASE_URL = $voiceprintBaseUrl
if ($voiceprintToken) { $env:VOICEPRINT_INTERNAL_TOKEN = $voiceprintToken }
if ($voiceprintRefSecret) { $env:VOICEPRINT_REF_SECRET = $voiceprintRefSecret }
# 声纹向量存储 Redis 地址（B 方案）：优先 VOICEPRINT_REDIS_URL，缺省回落 REDIS_URL。
# 8766 从 os.getenv 读，必须导出到环境；自定义 REDIS_PORT 的成员也能对上。
$voiceprintRedisUrl = Get-EnvValue 'VOICEPRINT_REDIS_URL'
if (-not $voiceprintRedisUrl) { $voiceprintRedisUrl = Get-EnvValue 'REDIS_URL' }
if (-not $voiceprintRedisUrl) { $voiceprintRedisUrl = 'redis://localhost:6379/0' }
$env:VOICEPRINT_REDIS_URL = $voiceprintRedisUrl

# CAMPPlus 权重：.env 没写就按 .cache/audio-models → .cache/models → var/models 找
# 这里只找不下载；找不到时 8766 仍起得来，但会回落 fixed 后端——只能验链路，不能识人
function Find-CampplusModel {
    $roots = @('.cache/audio-models/campplus', '.cache/audio-models', '.cache/models', 'var/models')
    foreach ($root in $roots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        $found = Get-ChildItem -Path $root -Filter '*campplus*.onnx' -File -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($found) { return $found.FullName }
    }
    return $null
}
$voiceprintModel = Get-EnvValue 'VOICEPRINT_MODEL_PATH'
if (-not $voiceprintModel) { $voiceprintModel = Find-CampplusModel }
if ($voiceprintModel) { $env:VOICEPRINT_MODEL_PATH = $voiceprintModel }

# ── 段0.5 Python 依赖自检：缺 dev/tts/audio 依赖自动补齐 ──
# 注意：uv sync 默认只装本次指定的 extra，漏了 dev 会把 ruff/pytest 卸掉。
if ($exe -eq 'uv') {
    Write-Host "同步 Python 依赖（--extra dev --extra tts --extra audio）..." -ForegroundColor Cyan
    & uv sync --extra dev --extra tts --extra audio
    if ($LASTEXITCODE -ne 0) {
        Write-Host "错误：uv sync 失败，检查网络、uv.lock 或代理设置。" -ForegroundColor Red
        exit 1
    }
}
& $exe @pyArgs -c "import edge_tts" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "提示：未安装 edge-tts，8765 无法云端合成，平板会回退浏览器本地合成。" -ForegroundColor Yellow
    Write-Host "      修复：uv sync --extra dev --extra tts --extra audio" -ForegroundColor Yellow
}
& $exe @pyArgs -c "import sherpa_onnx" 2>&1 | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "提示：未安装 sherpa-onnx，8766 起不了 CAMPPlus 后端，只能跑 fixed。" -ForegroundColor Yellow
    Write-Host "      修复：uv sync --extra dev --extra tts --extra audio" -ForegroundColor Yellow
}

# ── 段0.6 模型权重：缺就按脚本里写死的 URL + sha256 下载到 .cache/audio-models ──
# 地址不读台账：台账可改就等于可下载任意文件。校验不过脚本自己删半成品并退出 2。
if (-not $voiceprintModel) {
    Write-Host "CAMPPlus 权重缺失，按固定哈希下载（.cache/audio-models/campplus）..." -ForegroundColor Cyan
    & $exe @pyArgs scripts/fetch_speech_models.py --what speaker
    $fetchCode = $LASTEXITCODE
    if ($fetchCode -eq 2) {
        Write-Host "错误：权重哈希与脚本登记值不符，已删除半成品。检查网络/代理是否改写了文件。" -ForegroundColor Red
    } elseif ($fetchCode -ne 0) {
        Write-Host "错误：权重下载失败（退出码 $fetchCode）。可手动重试上面的命令。" -ForegroundColor Red
    }
    $voiceprintModel = Find-CampplusModel
    if ($voiceprintModel) { $env:VOICEPRINT_MODEL_PATH = $voiceprintModel }
}

# ── 段0.7 HTTPS 本地 CA 证书：缺则补签一次，已有就跳过 ──
# 每个成员 clone 后自动拿到带自己本机 IPv4 的 CA + 服务器证书，平板装一次 CA 即可。
# 只在三件套缺任一文件时生成：本地 CA 一旦重签，平板已装的信任就会失效，不能每次启动都签。
$caFile = 'deploy/dev-tls/ca.pem'
$certFile = 'deploy/dev-tls/cert.pem'
$keyFile = 'deploy/dev-tls/key.pem'
if ((-not (Test-Path -LiteralPath $caFile)) -or (-not (Test-Path -LiteralPath $certFile)) -or (-not (Test-Path -LiteralPath $keyFile))) {
    Write-Host "缺少本地 CA 证书，自动生成（含本机 IPv4 的 SAN）..." -ForegroundColor Cyan
    & $exe @pyArgs scripts/make_dev_cert.py
    if ($LASTEXITCODE -ne 0 -or (-not (Test-Path -LiteralPath $certFile))) {
        Write-Host "错误：证书生成失败，HTTPS/wss 将不可用。可手动重试：uv run python scripts/make_dev_cert.py" -ForegroundColor Red
    } else {
        Write-Host "已生成 $caFile / $certFile（平板需安装 $caFile 才会信任 HTTPS）。" -ForegroundColor Green
    }
}

# ── 段0.7b TLS 路径回填：证书齐备但 .env 两行为空时补上 ──
# 新同学 clone 后 deploy/dev-tls 是空目录（.gitignore 忽略），段0.7 会生成证书，
# 但 .env 从 .env.example 复制时 TLS 两行是空的 → main.py 的 _tls_files_ready 判定
# 退回 HTTP，而本脚本后面打印的却是 https 地址，两边矛盾且极难自查。
# 这里把路径补进 .env 让两者一致。只补空值：已有自定义路径原样保留；
# 证书不全时一行都不写，仍由 main.py 退回 HTTP（不让 uvicorn 崩在不存在的证书上）。
if ((Test-Path -LiteralPath $caFile) -and (Test-Path -LiteralPath $certFile) -and (Test-Path -LiteralPath $keyFile)) {
    $tlsPaths = [ordered]@{ 'TLS_CERTFILE' = 'deploy/dev-tls/cert.pem'; 'TLS_KEYFILE' = 'deploy/dev-tls/key.pem' }
    $envRaw = [System.IO.File]::ReadAllText($envPath)
    $envLines = @([System.IO.File]::ReadAllLines($envPath))
    $filled = @()
    foreach ($k in $tlsPaths.Keys) {
        # 行级匹配：先 Trim 去掉 CRLF 残留，避免 (?m) 正则被 \r 卡住而误判"未配置"
        $hasValue = $false
        foreach ($ln in $envLines) {
            if ($ln.Trim() -match "^$k\s*=\s*(\S.*)$") { $hasValue = $true; break }
        }
        if ($hasValue) { continue }
        $done = $false
        for ($i = 0; $i -lt $envLines.Count; $i++) {
            if ($envLines[$i].Trim() -match "^$k\s*=\s*$") {
                $envLines[$i] = "$k=$($tlsPaths[$k])"
                $done = $true
                break
            }
        }
        if (-not $done) { $envLines += "$k=$($tlsPaths[$k])" }
        $filled += $k
    }
    if ($filled.Count -gt 0) {
        $nl = if ($envRaw.Contains("`r`n")) { "`r`n" } else { "`n" }
        $tail = if ($envRaw.EndsWith("`n")) { $nl } else { '' }
        Write-Utf8NoBom $envPath ((($envLines -join $nl) + $tail))
        Write-Host "已回填 TLS 证书路径到 .env（$($filled -join ', ')），本机将以 HTTPS 启动。" -ForegroundColor Green
    }
}

# ── 段① FunASR（10096）：复用现成容器；端口空闲才由 Compose 拉起路线 A 镜像 ──
$funasrPort = if ($env:FUNASR_PORT) { [int]$env:FUNASR_PORT } else { 10096 }
$own = docker ps --filter 'name=sentryx-funasr' --filter 'status=running' -q
$listener = Get-NetTCPConnection -LocalPort $funasrPort -State Listen -ErrorAction SilentlyContinue
if (-not $own -and $listener) {
    Write-Host "端口 $funasrPort 已有 FunASR（课堂容器），复用，不另起容器。" -ForegroundColor Yellow
} elseif (-not $own) {
    $funasrImage = Get-ComposeServiceImage 'funasr'
    Write-Host "启动 FunASR（路线 A 镜像）..." -ForegroundColor Cyan
    docker compose up -d funasr
    if ($LASTEXITCODE -ne 0) {
        # 镜像拉取失败时，退回到本地镜像包（如果 deploy 里带了），保证离线也能起
        $tar = "deploy\voice\sentryx-funasr-0.1.13-routeA.tar"
        if (Test-Path -LiteralPath $tar) {
            Write-Host "拉取镜像失败，改用本地镜像包加载：$tar" -ForegroundColor Yellow
            docker load -i $tar
            if ($LASTEXITCODE -eq 0) {
                docker compose up -d funasr
            }
        }
    }
    if ($LASTEXITCODE -ne 0 -and $funasrImage) {
        # 再按 compose 里登记的地址直接拉一次，绕开 compose 的拉取包装
        Write-Host "按 docker-compose.yml 登记的地址重试：docker pull $funasrImage" -ForegroundColor Yellow
        docker pull $funasrImage
        if ($LASTEXITCODE -eq 0) {
            docker compose up -d funasr
        }
    }
    if ($LASTEXITCODE -ne 0) {
        Write-Host "错误：FunASR 镜像拉取失败，语音链路无法启动。" -ForegroundColor Red
        if ($funasrImage) {
            Write-Host "镜像下载地址（docker-compose.yml → services.funasr.image）：" -ForegroundColor Yellow
            Write-Host "  $funasrImage" -ForegroundColor Yellow
            Write-Host "请按该地址手动下载镜像包，执行 docker load -i <文件>，再重跑本脚本。" -ForegroundColor Yellow
        } else {
            Write-Host "未能解析 funasr.image，请打开 docker-compose.yml 查看镜像地址。" -ForegroundColor Yellow
        }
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

# ── 段② 自建语音信令（8765）：成员 4 voice_signaling_service.py（Python 3.12.8） ──
# FunASR 必须先就绪（段① L3 已通过）；信令服务把 WebRTC 音频直接送 FunASR 2pass
$signalingPort = if ($env:SIGNALING_PORT) { [int]$env:SIGNALING_PORT } else { 8765 }
$signalListener = Get-NetTCPConnection -LocalPort $signalingPort -State Listen -ErrorAction SilentlyContinue
if ($signalListener) {
    Write-Host "端口 $signalingPort 已有信令服务在监听，复用。" -ForegroundColor Yellow
} else {
    Write-Host "启动自建语音信令（Python 3.12.8）..." -ForegroundColor Cyan
    # token 必须与 .env 的 SPEECH_INTERNAL_TOKEN 一致；写死会让改过 token 的成员静默 503
    $speechToken = Get-EnvValue 'SPEECH_INTERNAL_TOKEN'
    if (-not $speechToken) { $speechToken = 'dev-token' }
    $signalArgs = @(
        'scripts/voice_signaling_service.py',
        '--host', '127.0.0.1',
        '--port', "$signalingPort",
        '--funasr-url', "wss://127.0.0.1:$funasrPort",
        '--funasr-insecure',
        '--token', $speechToken
    )
    # 8765 对外加密：证书取自 .env 的 TLS_CERTFILE/TLS_KEYFILE，缺省回落 deploy/dev-tls。
    # 带证书即 wss，companion 侧 SPEECH_SIGNALING_URL 必须同步为 wss://.../ws，否则协议不匹配连不上。
    $signalCert = Get-EnvValue 'TLS_CERTFILE'
    $signalKey = Get-EnvValue 'TLS_KEYFILE'
    if (-not $signalCert) { $signalCert = 'deploy/dev-tls/cert.pem' }
    if (-not $signalKey) { $signalKey = 'deploy/dev-tls/key.pem' }
    if ((Test-Path -LiteralPath $signalCert) -and (Test-Path -LiteralPath $signalKey)) {
        $signalArgs += @('--certfile', $signalCert, '--keyfile', $signalKey)
        Write-Host "信令服务启用 wss（$signalCert）" -ForegroundColor Cyan
    } else {
        Write-Host "提示：未找到证书 $signalCert / $signalKey，8765 仍以 ws 启动。" -ForegroundColor Yellow
    }
    if ($voiceprintToken) {
        # 少了这两个参数，8765 的 _maybe_match 会在入口直接 return，声纹永远不比对
        $signalArgs += @(
            '--voiceprint-url', $voiceprintBaseUrl,
            '--voiceprint-token', $voiceprintToken
        )
    }
    if ($exe -eq 'uv') {
        $allArgs = @('run', 'python') + $signalArgs
        $signalProc = Start-Process -FilePath 'uv' -ArgumentList $allArgs -NoNewWindow -PassThru
    } else {
        $signalProc = Start-Process -FilePath $exe -ArgumentList $signalArgs -NoNewWindow -PassThru
    }
    # 轮询端口就绪（最长 30s）
    $deadline = (Get-Date).AddSeconds(30)
    $ready = $false
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        if (Get-NetTCPConnection -LocalPort $signalingPort -State Listen -ErrorAction SilentlyContinue) {
            $ready = $true
            break
        }
    }
    if (-not $ready) {
        Write-Host "错误：信令服务 30 秒内未监听 $signalingPort，查看脚本日志。" -ForegroundColor Red
        exit 1
    }
}
Write-Host "自建信令 READY（$signalingPort）。" -ForegroundColor Green

# ── 段②.5 声纹服务（8766）：成员 4 voiceprint_service.py，宿主进程，不进 docker-compose ──
# 只承载候选比对；未配置或起不来时双人间保持 generic，ASR/TTS 与主链路不受影响
# 端口/token/伪名密钥已在段0.2 统一取好，这里只负责起进程与健康门禁
if (-not $voiceprintToken) {
    Write-Host "声纹段跳过：VOICEPRINT_INTERNAL_TOKEN 为空（声纹关闭，双人间保持 generic）。" -ForegroundColor Yellow
} elseif (Get-NetTCPConnection -LocalPort $voiceprintPort -State Listen -ErrorAction SilentlyContinue) {
    Write-Host "端口 $voiceprintPort 已有声纹服务在监听，复用。" -ForegroundColor Yellow
} else {
    if (-not $voiceprintRefSecret) {
        Write-Host "提示：VOICEPRINT_REF_SECRET 为空，companion 不会下发候选，声纹实际不生效。" -ForegroundColor Yellow
    }
    Write-Host "启动声纹服务（8766）..." -ForegroundColor Cyan
    $voiceprintArgs = @(
        'scripts/voiceprint_service.py',
        '--host', '127.0.0.1',
        '--port', "$voiceprintPort",
        '--token', $voiceprintToken
    )
    if ($voiceprintModel) {
        Write-Host "声纹后端：CAMPPlus（$voiceprintModel）" -ForegroundColor Cyan
        $voiceprintArgs += @('--model', $voiceprintModel)
    } else {
        Write-Host "声纹后端：fixed（未找到 campplus onnx，只验链路、不能识人）" -ForegroundColor Yellow
    }
    if ($exe -eq 'uv') {
        $voiceprintProc = Start-Process -FilePath 'uv' -ArgumentList (@('run', 'python') + $voiceprintArgs) -NoNewWindow -PassThru
    } else {
        $voiceprintProc = Start-Process -FilePath $exe -ArgumentList $voiceprintArgs -NoNewWindow -PassThru
    }
    # 健康门禁：/health 回 status=ok 才算就绪，不把「进程起了」当成功
    $deadline = (Get-Date).AddSeconds(30)
    $voiceprintReady = $false
    while ((Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
        try {
            $health = Invoke-RestMethod -Uri "http://127.0.0.1:$voiceprintPort/health" -TimeoutSec 2
            if ($health.status -eq 'ok') { $voiceprintReady = $true; break }
        } catch {
            # 服务还在起：继续轮询
        }
    }
    if (-not $voiceprintReady) {
        Write-Host "警告：声纹服务 30 秒内未就绪，声纹降级为 generic，语音主链路不受影响。" -ForegroundColor Yellow
    }
}
if ($voiceprintToken) {
    # 只按 /health 判定，避免进程起歪了还打印 READY
    try {
        $finalHealth = Invoke-RestMethod -Uri "http://127.0.0.1:$voiceprintPort/health" -TimeoutSec 2
        if ($finalHealth.status -eq 'ok') {
            Write-Host "声纹服务 READY（$voiceprintPort）。" -ForegroundColor Green
        } else {
            Write-Host "声纹服务未就绪（$voiceprintPort），双人间保持 generic。" -ForegroundColor Yellow
        }
    } catch {
        Write-Host "声纹服务未就绪（$voiceprintPort），双人间保持 generic。" -ForegroundColor Yellow
    }
}

# ── 段③ 平板静态资源：dist 缺失或源码更新时自动重建 ──
# 不重建会导致 companion 启动时挂载旧页面，出现「改了前端但页面没变」的假故障
$padSrc = "frontend\pad"
$padDist = "frontend\pad\dist"
$needBuild = -not (Test-Path -LiteralPath $padDist)
if (-not $needBuild) {
    $newestSrc = Get-ChildItem -Recurse -File -LiteralPath $padSrc |
        Where-Object { $_.FullName -notmatch '\\dist\\' } |
        Sort-Object LastWriteTimeUtc -Descending |
        Select-Object -First 1
    if ($newestSrc -and $newestSrc.LastWriteTimeUtc -gt (Get-Item -LiteralPath $padDist).LastWriteTimeUtc) {
        $needBuild = $true
    }
}
if ($needBuild) {
    Write-Host "构建平板静态资源（frontend/pad/dist）..." -ForegroundColor Cyan
    if ($exe -eq 'uv') { & uv run python scripts/build_pad.py }
    else { & $exe $prefix scripts\build_pad.py }
    if ($LASTEXITCODE -ne 0) {
        Write-Host "错误：build_pad.py 失败，/pad 将不可用。" -ForegroundColor Red
        exit 1
    }
} else {
    Write-Host "平板静态资源已是最新，跳过构建。" -ForegroundColor Yellow
}

Write-Host "执行数据库迁移（alembic upgrade head）..." -ForegroundColor Cyan
& $exe $prefix alembic upgrade head
if ($LASTEXITCODE -ne 0) {
    Write-Host "错误：迁移失败。确认 .env 的 DATABASE_URL 与容器端口一致。" -ForegroundColor Red
    exit 1
}

Write-Host "写入教学种子数据（幂等）..." -ForegroundColor Cyan
& $exe $prefix scripts\seed_teaching.py
if ($LASTEXITCODE -ne 0) {
    Write-Host "警告：种子写入失败，平板登录会退化为演示模式（不影响启动）。" -ForegroundColor Yellow
}

if ($NoApp) {
    Write-Host "依赖已就绪，未启动应用（-NoApp）。" -ForegroundColor Green
    exit 0
}

# ── 访问指南：启动前打出来，避免新人踩 0.0.0.0 / 证书 / 防火墙 三个坑 ──
Write-Host ""
Write-Host "═══════════════════════════════════════════════════════════" -ForegroundColor Cyan
Write-Host "  访问地址（复制到浏览器）" -ForegroundColor Cyan
Write-Host "═══════════════════════════════════════════════════════════" -ForegroundColor Cyan
Write-Host ""
Write-Host "  管理后台（登录页）：" -ForegroundColor White
Write-Host "    https://127.0.0.1:8000/     运营 / 护工 / 医生 / 家属 用这里登" -ForegroundColor White
Write-Host "  平板端（数字人）：" -ForegroundColor White
Write-Host "    https://127.0.0.1:8000/pad/?device=pad_demo_01   长者设备，自动登录" -ForegroundColor White
Write-Host "  Swagger 文档：" -ForegroundColor White
Write-Host "    https://127.0.0.1:8000/docs" -ForegroundColor White
Write-Host ""
Write-Host "  ⚠ 不要用 https://0.0.0.0:8000  —— 0.0.0.0 是服务端监听地址，客户端必须连 127.0.0.1" -ForegroundColor Yellow
Write-Host "  ⚠ 自签证书首次访问会弹警告     —— 点「高级」→「继续前往」即可，开发环境不用换正式证书" -ForegroundColor Yellow
Write-Host ""
# 防火墙自检：Public profile 下 Block python.exe 会导致 LISTENING 但连不上
try {
    $pyPath = (Get-Command python -ErrorAction Stop).Source
    $blocked = Get-NetFirewallRule -Direction Inbound -Action Block -Enabled True -ErrorAction SilentlyContinue |
               Get-NetFirewallApplicationFilter -ErrorAction SilentlyContinue |
               Where-Object { $_.Program -eq $pyPath }
    if ($blocked) {
        Write-Host "  🔍 检测到防火墙有 python.exe 入站 Block 规则（Public profile 常见）。" -ForegroundColor Yellow
        Write-Host "      companion 会 LISTENING 但浏览器连不上。修复（管理员 PowerShell）：" -ForegroundColor Yellow
        Write-Host '       New-NetFirewallRule -DisplayName "Companion 8000" -Direction Inbound' -ForegroundColor DarkGray
        Write-Host '         -Action Allow -Protocol TCP -LocalPort 8000 -Program "' + $pyPath + '"' -ForegroundColor DarkGray
        Write-Host ""
    }
} catch {
    # 无权限或命令不存在时静默跳过，不影响启动
}
Write-Host "═══════════════════════════════════════════════════════════" -ForegroundColor Cyan
Write-Host ""

Write-Host "启动 FastAPI（TLS 已启用，证书 deploy/dev-tls/）..." -ForegroundColor Green
# 走 companion console script → main.py::run()，TLS 与 Origin 配置在单一入口读取（Day05）
if (Get-Command uv -ErrorAction SilentlyContinue) {
    uv run companion
} elseif (Test-Path -LiteralPath ".venv\Scripts\companion.exe") {
    & ".venv\Scripts\companion.exe"
} else {
    Write-Host "错误：未找到 companion 命令，先完成 uv sync --extra dev。" -ForegroundColor Red
    exit 1
}