$ErrorActionPreference = "SilentlyContinue"

$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$PidFile = Join-Path $Root "local-data\pids.json"

if (-not (Test-Path $PidFile)) {
    Write-Host "没有找到 local-data\pids.json，服务可能没有通过 local-start.ps1 启动。"
    exit 0
}

$Pids = Get-Content $PidFile -Raw | ConvertFrom-Json
foreach ($ProcessId in @($Pids.gateway_pid, $Pids.web_pid)) {
    if ($ProcessId) {
        Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "已停止进程 $ProcessId"
    }
}

Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
Write-Host "本地测试服务已停止。"
