param(
    [ValidateSet("all", "caac", "zhaobiao")]
    [string]$Source = "all",
    [int]$Days = 0
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$env:PYTHONUTF8 = "1"

if ($Days -lt 0 -or $Days -gt 365) {
    throw "Days 必须为 1 到 365；省略或传 0 时使用自动补抓范围。"
}

$projectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location -LiteralPath $projectRoot
$crawler = Join-Path $projectRoot ".venv\Scripts\caac-tender-crawler.exe"
if (-not (Test-Path -LiteralPath $crawler)) {
    throw "虚拟环境不存在，请先运行 deploy\windows\bootstrap.ps1。"
}
$logDir = Join-Path $projectRoot "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$timestamp = Get-Date -Format "yyyyMMdd_HHmmss"
$logPath = Join-Path $logDir "sync-all_$timestamp.log"

$arguments = @(
    "sync-all",
    "--source", $Source,
    "--db-path", (Join-Path $projectRoot "data\caac_tenders.sqlite3"),
    "--keywords", (Join-Path $projectRoot "config\keywords.toml"),
    "--relevance", (Join-Path $projectRoot "config\relevance.toml"),
    "--output-dir", (Join-Path $projectRoot "output\daily"),
    "--lock-path", (Join-Path $projectRoot "data\caac_tender_sync.lock")
)
if ($Days -gt 0) {
    $arguments += @("--days", $Days)
}

Write-Host "开始统一抓取，日志：$logPath"
& $crawler @arguments 2>&1 | Tee-Object -FilePath $logPath
$exitCode = $LASTEXITCODE
Write-Host "任务结束，退出码：$exitCode"
if ($Host.Name -eq "ConsoleHost") {
    Read-Host "按 Enter 键关闭窗口"
}
exit $exitCode
