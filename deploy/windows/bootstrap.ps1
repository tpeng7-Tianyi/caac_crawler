param(
    [switch]$SkipShortcuts
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$env:PYTHONUTF8 = "1"

$projectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location -LiteralPath $projectRoot

function Find-PythonCommand {
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) { return @($py.Source, "-3.11") }
    $python = Get-Command python -ErrorAction SilentlyContinue
    if ($python) { return @($python.Source) }
    throw "未找到 Python。请先安装 Python 3.11 或更高版本，并勾选 Add Python to PATH。"
}

$pythonCommand = @(Find-PythonCommand)
$pythonExe = $pythonCommand[0]
$pythonPrefix = @()
if ($pythonCommand.Count -gt 1) { $pythonPrefix = $pythonCommand[1..($pythonCommand.Count - 1)] }

& $pythonExe @pythonPrefix -c "import sys; assert sys.version_info >= (3, 11), sys.version"
if ($LASTEXITCODE -ne 0) { throw "Python 版本必须为 3.11 或更高。" }

$chromeCandidates = @(
    "$env:ProgramFiles\Google\Chrome\Application\chrome.exe",
    "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe",
    "$env:LOCALAPPDATA\Google\Chrome\Application\chrome.exe"
)
if (-not ($chromeCandidates | Where-Object { $_ -and (Test-Path -LiteralPath $_) })) {
    throw "未找到 Google Chrome 稳定版，请先安装 Chrome。"
}

$node = Get-Command node -ErrorAction SilentlyContinue
$npm = Get-Command npm -ErrorAction SilentlyContinue
if (-not $node -or -not $npm) {
    throw "未找到 Node.js/npm。请先安装 Node.js LTS。"
}

if (-not (Test-Path -LiteralPath ".venv\Scripts\python.exe")) {
    & $pythonExe @pythonPrefix -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw "创建Python虚拟环境失败。" }
}
$venvPython = Join-Path $projectRoot ".venv\Scripts\python.exe"
& $venvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "升级pip失败。" }
$requirementsLock = Join-Path $PSScriptRoot "requirements.lock.txt"
& $venvPython -m pip install --requirement $requirementsLock
if ($LASTEXITCODE -ne 0) { throw "安装锁定版本依赖失败。" }
& $venvPython -m pip install --no-deps --editable $projectRoot
if ($LASTEXITCODE -ne 0) { throw "安装项目命令失败。" }

& $node.Source -e "import('@oai/artifact-tool')" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "正在安装 Excel 导出组件 @oai/artifact-tool……"
    & $npm.Source install --no-save --no-package-lock "@oai/artifact-tool"
    if ($LASTEXITCODE -ne 0) { throw "Excel 导出组件安装失败。" }
}

New-Item -ItemType Directory -Force -Path (Join-Path $projectRoot "logs") | Out-Null

if (-not $SkipShortcuts) {
    $shell = New-Object -ComObject WScript.Shell
    $desktop = [Environment]::GetFolderPath("Desktop")
    $shortcut = $shell.CreateShortcut((Join-Path $desktop "民航招标统一抓取.lnk"))
    $shortcut.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $runner = Join-Path $PSScriptRoot "run-sync-all.ps1"
    $shortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$runner`""
    $shortcut.WorkingDirectory = $projectRoot
    $shortcut.Save()

    $dashboardShortcut = $shell.CreateShortcut((Join-Path $desktop "民航招标看板.lnk"))
    $dashboardShortcut.TargetPath = $shortcut.TargetPath
    $dashboardRunner = Join-Path $PSScriptRoot "run-dashboard.ps1"
    $dashboardShortcut.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$dashboardRunner`""
    $dashboardShortcut.WorkingDirectory = $projectRoot
    $dashboardShortcut.Save()
}

Write-Host "安装完成。项目目录：$projectRoot"
Write-Host "统一抓取入口：deploy\windows\run-sync-all.ps1"
