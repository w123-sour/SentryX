# 平板局域网 HTTPS 入口（U7 方案 A 落地）：制证自检 + 防火墙 + Origin 白名单 + TLS 启动 companion
# 不改动 dev.ps1 / config.py / main.py；只新增本脚本与 docs/development/pad-lan-https.md
# 用法：.\scripts\dev_https.ps1                 默认 8443，绑 0.0.0.0（防火墙仅专用网络放行）
#       .\scripts\dev_https.ps1 -Port 8443 -BindHost 192.168.1.23   只绑指定网卡（更收敛）
#       .\scripts\dev_https.ps1 -RegenCert      IP 变了重签证书（客户端需重装 ca.pem）
#       .\scripts\dev_https.ps1 -SkipFirewall   不动防火墙（自行保证入站放行）
# 前置：先 .\scripts\dev.ps1 -NoApp 起依赖 + FunASR + 8765 + 建表；本脚本只起 TLS companion
param(
    [int]$Port = 8443,
    [string]$BindHost = "0.0.0.0",
    [switch]$RegenCert,
    [switch]$SkipFirewall
)

$ErrorActionPreference = "Continue"
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)

# 选择 Python 执行器：优先 uv，其次项目自带 .venv（与 dev.ps1 同口径）
if (Get-Command uv -ErrorAction SilentlyContinue) {
    $exe = "uv"
} elseif (Test-Path -LiteralPath ".venv\Scripts\python.exe") {
    $exe = ".venv\Scripts\python.exe"
} else {
    Write-Host "错误：未找到 uv 或 .venv。先执行：pip install uv; uv venv; uv sync --extra dev" -ForegroundColor Red
    exit 1
}
$pyArgs = if ($exe -eq 'uv') { @('run', 'python') } else { @() }
$uvRunArgs = if ($exe -eq 'uv') { @('run', '--frozen', '--extra', 'dev') } else { @() }

$cert = "deploy/dev-tls/cert.pem"
$key = "deploy/dev-tls/key.pem"
$ca = "deploy/dev-tls/ca.pem"

# 1) 证书：缺失或 -RegenCert 才重签（重签=新 CA，客户端必须重装 ca.pem）
if ($RegenCert -or -not (Test-Path -LiteralPath $cert) -or -not (Test-Path -LiteralPath $key)) {
    Write-Host "生成本地 CA + 服务器证书（scripts/make_dev_cert.py，自动带本机局域网 IPv4）..." -ForegroundColor Cyan
    & $exe @pyArgs scripts/make_dev_cert.py
    if ($LASTEXITCODE -ne 0) { Write-Host "错误：制证失败。" -ForegroundColor Red; exit 1 }
} else {
    # 已存在：检查 SAN 是否覆盖当前局域网 IP（DHCP 换 IP 后证书会失配）
    $check = & $exe @pyArgs -c "import ipaddress,socket;from cryptography import x509;c=x509.load_pem_x509_certificate(open('deploy/dev-tls/cert.pem','rb').read());san=[str(v.value) for v in c.extensions.get_extension_for_class(x509.SubjectAlternativeName).value];ips=sorted({i[4][0] for i in socket.getaddrinfo(socket.gethostname(),None,socket.AF_INET) if not i[4][0].startswith('127.')});missing=[i for i in ips if i not in san];print('MISSING='+','.join(missing))"
    if ($check -match "MISSING=(.+)") {
        Write-Host "警告：证书 SAN 不含当前局域网 IP：$($Matches[1])。平板用这些 IP 访问会报证书错误。" -ForegroundColor Yellow
        Write-Host "      处理：.\scripts\dev_https.ps1 -RegenCert，然后客户端重装 deploy/dev-tls/ca.pem。" -ForegroundColor Yellow
    }
}

# 2) 防火墙：仅专用网络入站放行；非管理员会失败，给出手动命令不阻断启动
$ruleName = "SentryX Dev HTTPS $Port"
if (-not $SkipFirewall) {
    $existing = Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue
    if (-not $existing) {
        try {
            New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort $Port -Profile Private -Action Allow -ErrorAction Stop | Out-Null
            Write-Host "已建防火墙入站规则：$ruleName（仅专用网络）" -ForegroundColor Green
        } catch {
            Write-Host "警告：建防火墙规则失败（通常需管理员）。请以管理员 PowerShell 手动执行一次：" -ForegroundColor Yellow
            Write-Host "      New-NetFirewallRule -DisplayName '$ruleName' -Direction Inbound -Protocol TCP -LocalPort $Port -Profile Private -Action Allow" -ForegroundColor Yellow
        }
    }
}

# 3) Origin 白名单：默认回环源 + 本端口回环 + 各局域网 IP（WS 信令按 Origin 校验）
$envText = if (Test-Path -LiteralPath ".env") { Get-Content -LiteralPath ".env" -Raw } else { "" }
$m = [regex]::Match($envText, "(?m)^[ \t]*SIGNALING_ORIGINS[ \t]*=[ \t]*([^\r\n]*)\r?$")
$base = if ($m.Success -and $m.Groups[1].Value.Trim()) { $m.Groups[1].Value.Trim() } else { "http://127.0.0.1:8000,https://127.0.0.1:8000" }
$origins = [System.Collections.Generic.List[string]]::new()
foreach ($o in $base.Split(",")) { if ($o.Trim()) { $origins.Add($o.Trim()) } }
foreach ($o in @("https://127.0.0.1:$Port", "http://127.0.0.1:$Port")) { if (-not $origins.Contains($o)) { $origins.Add($o) } }
$lanIps = & $exe @pyArgs -c "import socket;print(','.join(sorted({i[4][0] for i in socket.getaddrinfo(socket.gethostname(),None,socket.AF_INET) if not i[4][0].startswith('127.')})))"
foreach ($ip in $lanIps.Split(",")) { if ($ip) { $o = "https://${ip}:$Port"; if (-not $origins.Contains($o)) { $origins.Add($o) } } }
$env:SIGNALING_ORIGINS = $origins -join ","
Write-Host "SIGNALING_ORIGINS=$($env:SIGNALING_ORIGINS)" -ForegroundColor Cyan

# 4) 依赖自检：FunASR 10096 不在只告警（语音会 503/1008，先跑 dev.ps1 -NoApp）
$funasr = Test-NetConnection -ComputerName 127.0.0.1 -Port 10096 -WarningAction SilentlyContinue
if (-not $funasr.TcpTestSucceeded) {
    Write-Host "警告：FunASR 10096 未就绪。先执行 .\scripts\dev.ps1 -NoApp 起依赖与信令。" -ForegroundColor Yellow
}

# 5) 启动 TLS companion（前台运行，Ctrl+C 停止）
Write-Host ""
Write-Host "平板/客户端访问：https://<本机局域网IP>:$Port/pad/  （自测 https://127.0.0.1:$Port/pad/）" -ForegroundColor Green
Write-Host "客户端信任：安装 $ca（或证书警告页点一次继续访问）" -ForegroundColor Green
Write-Host "收尾：演示后卸载客户端 ca.pem 信任；Remove-NetFirewallRule -DisplayName '$ruleName'" -ForegroundColor Yellow
Write-Host ""
if ($exe -eq "uv") {
    & uv @uvRunArgs uvicorn companion.main:app --host $BindHost --port $Port --ssl-certfile $cert --ssl-keyfile $key
} else {
    & $exe -m uvicorn companion.main:app --host $BindHost --port $Port --ssl-certfile $cert --ssl-keyfile $key
}