$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Data = Join-Path $Root "local-data"
$InDir = Join-Path $Data "in"
$OutDir = Join-Path $Data "out"
$StateDir = Join-Path $Data "state"
$LogDir = Join-Path $Data "logs"
$PidFile = Join-Path $Data "pids.json"
$Video = Join-Path $InDir "demo.mp4"

New-Item -ItemType Directory -Force -Path $InDir, $OutDir, $StateDir, $LogDir | Out-Null

if (-not (Test-Path $Video)) {
    & ffmpeg -hide_banner -loglevel error -y `
        -f lavfi -i "color=c=black:s=640x360:d=4" `
        -f lavfi -i "sine=frequency=440:duration=4" `
        -c:v libx264 -preset ultrafast -c:a aac -shortest $Video
}

$Python = (Get-Command python).Source
$env:PYTHONUNBUFFERED = "1"
$env:TZ = "Asia/Shanghai"
$env:WATCH_DIR = $InDir
$env:OUTPUT_DIR = $OutDir
$env:STATE_DIR = $StateDir
$env:ASR_BASE_URL = "http://127.0.0.1:18080/v1"
$env:ASR_API_KEY = ""
$env:ASR_MODEL = "whisper-1"
$env:LLM_BASE_URL = "http://127.0.0.1:18080/v1"
$env:LLM_API_KEY = ""
$env:LLM_MODEL = "mock-translator"
$env:LLM_FALLBACK_ENABLED = "true"
$env:LLM_FALLBACK_BASE_URL = "http://127.0.0.1:3425/v1"
$env:LLM_FALLBACK_MODEL = "group/gemini"
$env:DELETE_SOURCE = "false"
$env:STABLE_SECONDS = "5"
$env:SCAN_INTERVAL = "5"
$env:MIN_FILE_MB = "0.0001"
$env:PROCESS_EXISTING = "true"
$env:API_RETRIES = "0"
$env:LOG_LEVEL = "INFO"
$env:WEB_HOST = "127.0.0.1"
$env:WEB_PORT = "8787"
$env:WEB_USERNAME = "admin"
$env:WEB_PASSWORD = "fnos-local-2026"
$env:WEB_SECRET_KEY = "local-demo-secret-2f7c1b3a"
$env:WEB_COOKIE_SECURE = "false"

$Gateway = Start-Process -FilePath $Python `
    -ArgumentList @("tools\mock_gateway.py", "--port", "18080") `
    -WorkingDirectory $Root `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogDir "gateway.out.log") `
    -RedirectStandardError (Join-Path $LogDir "gateway.err.log") `
    -PassThru

Start-Sleep -Seconds 1

$Web = Start-Process -FilePath $Python `
    -ArgumentList @("-m", "subtitle_pipeline", "--web", "--host", "127.0.0.1", "--port", "8787") `
    -WorkingDirectory $Root `
    -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $LogDir "web.out.log") `
    -RedirectStandardError (Join-Path $LogDir "web.err.log") `
    -PassThru

@{
    gateway_pid = $Gateway.Id
    web_pid = $Web.Id
    started_at = (Get-Date).ToString("s")
} | ConvertTo-Json | Set-Content -Path $PidFile -Encoding utf8

$Ready = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    try {
        $Health = Invoke-RestMethod -Uri "http://127.0.0.1:8787/healthz" -TimeoutSec 3
        if ($Health.ok) {
            $Ready = $true
            break
        }
    } catch {
        if ($Web.HasExited) {
            break
        }
    }
}

if (-not $Ready) {
    Write-Host "Web 服务没有正常启动。日志："
    Write-Host (Join-Path $LogDir "web.err.log")
    Get-Content (Join-Path $LogDir "web.err.log") -Tail 40 -ErrorAction SilentlyContinue
    exit 1
}

Write-Host "本地测试服务已启动"
Write-Host "地址: http://127.0.0.1:8787"
Write-Host "用户名: admin"
Write-Host "密码: fnos-local-2026"
Write-Host "演示网关: http://127.0.0.1:18080/v1 (固定假字幕)"
Write-Host "演示视频: $Video"
Write-Host "输出目录: $OutDir"
Write-Host "停止服务: powershell -ExecutionPolicy Bypass -File .\local-stop.ps1"
