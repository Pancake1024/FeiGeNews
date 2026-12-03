$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$venv = Join-Path $root ".venv\Scripts\python.exe"
if (Test-Path $venv) {
    & $venv -m newsbot @args
} else {
    & py -3 -m newsbot @args
}
exit $LASTEXITCODE
