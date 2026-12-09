# 生成 AC7 四类断句样例（慢说 / 句中停顿 / 否定词 / 数字），使用本机中文 SAPI。
# 输出目录 scripts/fixtures/ac7 不入库，样例清单 scripts/fixtures/ac7_samples.json 入库。

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech

$root = Split-Path -Parent $PSScriptRoot
$manifestPath = Join-Path $root 'scripts\fixtures\ac7_samples.json'
$outDir = Join-Path $root 'scripts\fixtures\ac7'
New-Item -ItemType Directory -Force -Path $outDir | Out-Null

$manifest = Get-Content $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono
)

foreach ($sample in $manifest.samples) {
    $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
    $synth.SelectVoice('Microsoft Huihui Desktop')
    $synth.Rate = if ($null -ne $sample.rate) { [int]$sample.rate } else { 0 }
    $path = Join-Path $outDir ($sample.id + '.wav')
    $synth.SetOutputToWaveFile($path, $format)

    $rate = if ($null -ne $sample.rate) { [int]$sample.rate } else { 0 }

    if ($sample.pause_after) {
        $before = [System.Security.SecurityElement]::Escape($sample.pause_after)
        $after = [System.Security.SecurityElement]::Escape(
            $sample.text.Substring($sample.pause_after.Length)
        )
        $body = "$before<break time=""$($sample.pause_ms)ms""/>$after"
    } else {
        $body = [System.Security.SecurityElement]::Escape($sample.text)
    }

    $ssml = @"
<speak version="1.0" xmlns="http://www.w3.org/2001/10/synthesis" xml:lang="zh-CN">
  <voice name="Microsoft Huihui Desktop">
    <prosody rate="0%">$body</prosody>
  </voice>
</speak>
"@
    $synth.SpeakSsml($ssml)
    $synth.Dispose()
    $size = (Get-Item $path).Length
    Write-Host ("生成 {0} ({1} 字节)" -f $sample.id, $size)
}

Write-Host "完成：$outDir"
