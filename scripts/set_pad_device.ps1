# 切换长者平板演示设备凭证 —— 生成 frontend/pad/device-cred.json（本机配置，不入库）
# 用法：.\scripts\set_pad_device.ps1 -Device pad_demo_02
#       .\scripts\set_pad_device.ps1 -Device my_pad -Token my-secret-token
# 三台演示设备各配一份本地凭证文件，切换演示对象 = 换配置文件（不改网址，设计方案 §5.2）
param(
    [Parameter(Mandatory = $true)][string]$Device,
    [string]$Token
)

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath (Split-Path -Parent $PSScriptRoot)

# 演示设备的注册凭证与 platform/seed.py REGISTRATIONS 对齐（仅演示用）
$demoTokens = @{
    'pad_demo_01' = 'reg-pad-01'
    'pad_demo_02' = 'reg-pad-02'
    'pad_demo_03' = 'reg-pad-03'
}
if (-not $Token) {
    if (-not $demoTokens.ContainsKey($Device)) {
        Write-Host "错误：设备 $Device 不在演示表里，请用 -Token 显式指定注册凭证。" -ForegroundColor Red
        exit 1
    }
    $Token = $demoTokens[$Device]
}

$outDir = "frontend\pad"
$outPath = Join-Path $outDir "device-cred.json"
$json = "{`"device_id`": `"$Device`", `"registration_token`": `"$Token`"}`n"
[System.IO.File]::WriteAllText((Join-Path (Get-Location) $outPath), $json, (New-Object System.Text.UTF8Encoding($false)))
Write-Host "已写入 $outPath（device_id=$Device）" -ForegroundColor Green

# dist 已存在就同步一份，免得还要重新构建才生效
$distPath = "frontend\pad\dist\device-cred.json"
if (Test-Path -LiteralPath "frontend\pad\dist") {
    Copy-Item -LiteralPath $outPath -Destination $distPath -Force
    Write-Host "已同步到 $distPath" -ForegroundColor Green
}
Write-Host "重启/刷新平板页后生效。"
