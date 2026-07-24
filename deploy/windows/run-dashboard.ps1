$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$env:PYTHONUTF8 = "1"

$projectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location -LiteralPath $projectRoot
$python = Join-Path $projectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "虚拟环境不存在，请先运行 deploy\windows\bootstrap.ps1。"
}

& $python -m streamlit run (Join-Path $projectRoot "streamlit_app.py")
exit $LASTEXITCODE
