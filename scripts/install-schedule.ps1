param(
    [switch]$Post
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not $Post) {
    Write-Host "No task installed."
    Write-Host "Draft only:  .\scripts\run.ps1"
    Write-Host "Scheduled post: .\scripts\install-schedule.ps1 -Post"
    exit 1
}

$venv = Join-Path $root ".venv\Scripts\python.exe"
if (Test-Path $venv) {
    $python = $venv
    $arguments = "-m newsbot auto"
} else {
    $python = (Get-Command py).Source
    $arguments = "-3 -m newsbot auto"
}

$action = New-ScheduledTaskAction -Execute $python -Argument $arguments -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Days 9999)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName "WorldNewsToX" -Action $action -Trigger $trigger -Settings $settings -Description "Repost a watched X account when it matches, otherwise post one world news item each hour." -Force | Out-Null
Write-Host "Installed task WorldNewsToX. Posts follow X_MIN_INTERVAL_MINUTES."
Write-Host 'Remove it with: Unregister-ScheduledTask -TaskName WorldNewsToX -Confirm:$false'
