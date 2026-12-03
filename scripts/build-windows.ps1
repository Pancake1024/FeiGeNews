$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    py -3 -m venv .venv
    $python = Join-Path $root ".venv\Scripts\python.exe"
}
& $python -m pip install -r requirements.txt pyinstaller
& $python -m PyInstaller --noconfirm --clean --onefile --windowed --name "FeiGeNews" `
    --hidden-import requests `
    --hidden-import requests_oauthlib `
    --hidden-import oauthlib `
    --hidden-import certifi `
    --hidden-import urllib3 `
    --hidden-import newsbot.schedule_win `
    --hidden-import newsbot.tray_win `
    --hidden-import newsbot.single_instance `
    launch.py
Copy-Item -Force (Join-Path $root "dist\FeiGeNews.exe") (Join-Path $root "FeiGeNews.exe")
Write-Host "Built: $root\FeiGeNews.exe"
