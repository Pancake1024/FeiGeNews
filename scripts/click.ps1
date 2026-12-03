param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('draft', 'post', 'skip', 'latest', 'history', 'doctor', 'install', 'pause', 'resume', 'remove')]
    [string]$Action
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$taskName = 'WorldNewsToX'

function Invoke-Newsbot {
    param([string[]]$NewsArgs = @())
    if ($NewsArgs.Count -gt 0) {
        & "$PSScriptRoot\run.ps1" @NewsArgs
    } else {
        & "$PSScriptRoot\run.ps1"
    }
    if ($null -ne $LASTEXITCODE) {
        exit $LASTEXITCODE
    }
}

function Confirm-Action {
    param([string]$Prompt)
    $answer = (Read-Host $Prompt).Trim()
    return ($answer -eq 'Y' -or $answer -eq 'y')
}

function Get-NewsTask {
    Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
}

function Get-IntervalMinutes {
    $minutes = 60
    $path = Join-Path $root '.env'
    if (-not (Test-Path $path)) {
        return $minutes
    }
    foreach ($line in Get-Content -LiteralPath $path -Encoding UTF8) {
        if ($line -match '^\s*X_MIN_INTERVAL_MINUTES\s*=\s*(\d+)\s*$') {
            $value = [int]$Matches[1]
            if ($value -gt 0) {
                $minutes = $value
            }
        }
    }
    return $minutes
}

function Test-EnvFile {
    $path = Join-Path $root '.env'
    if (-not (Test-Path $path)) {
        return $false
    }
    $map = @{}
    foreach ($line in Get-Content -Encoding UTF8 $path) {
        $text = $line.Trim()
        if (-not $text -or $text.StartsWith('#') -or -not $text.Contains('=')) {
            continue
        }
        $index = $text.IndexOf('=')
        $key = $text.Substring(0, $index).Trim()
        $value = $text.Substring($index + 1).Trim().Trim('"').Trim("'")
        $map[$key] = $value
    }
    foreach ($key in @('X_CLIENT_ID', 'X_CLIENT_SECRET', 'X_ACCESS_TOKEN', 'X_REFRESH_TOKEN')) {
        if (-not $map.ContainsKey($key) -or [string]::IsNullOrWhiteSpace($map[$key])) {
            return $false
        }
    }
    return $true
}

switch ($Action) {
    'draft' {
        [Console]::Title = '手动启动'
        Invoke-Newsbot @()
    }
    'post' {
        [Console]::Title = '发帖'
        Write-Host '即将把当前草稿发到 X。'
        if (-not (Confirm-Action '输入 Y 后回车确认')) {
            Write-Host '已取消。'
            exit 0
        }
        Invoke-Newsbot @('post')
    }
    'skip' {
        [Console]::Title = '换一条'
        Invoke-Newsbot @('skip')
    }
    'latest' {
        [Console]::Title = '重新挑选'
        Invoke-Newsbot @('next', '--latest')
    }
    'history' {
        [Console]::Title = '查看记录'
        Invoke-Newsbot @('history')
    }
    'doctor' {
        [Console]::Title = '检查配置'
        Invoke-Newsbot @('doctor')
    }
    'install' {
        [Console]::Title = '自动运行'
        $minutes = Get-IntervalMinutes
        Write-Host "将按发帖间隔每 $minutes 分钟自动发一条到 X。电脑需要开着并保持登录。"
        if (-not (Confirm-Action '输入 Y 后回车开始')) {
            Write-Host '已取消。'
            exit 0
        }
        if (-not (Test-EnvFile)) {
            Write-Host '还没有配好 .env。请先按使用说明填写 OAuth 2.0 的四项令牌，再双击一次。'
            exit 1
        }
        & "$PSScriptRoot\install-schedule.ps1" -Post
        if ($LASTEXITCODE -and $LASTEXITCODE -ne 0) {
            exit $LASTEXITCODE
        }
        Write-Host "已启动自动运行。大约 2 分钟后第一次发帖，之后每 $minutes 分钟一条。"
        Write-Host '要停掉时，双击「停止」。'
    }
    'pause' {
        [Console]::Title = '停止'
        if (-not (Get-NewsTask)) {
            Write-Host '没有正在运行的自动任务。'
            exit 0
        }
        Disable-ScheduledTask -TaskName $taskName | Out-Null
        Write-Host '已停止自动发帖。任务还留着，双击「恢复自动运行」可以继续。'
    }
    'resume' {
        [Console]::Title = '恢复自动运行'
        if (-not (Get-NewsTask)) {
            Write-Host '没有自动任务。请先双击「自动运行」。'
            exit 1
        }
        Enable-ScheduledTask -TaskName $taskName | Out-Null
        Write-Host '已恢复自动发帖。'
    }
    'remove' {
        [Console]::Title = '彻底删除自动任务'
        if (-not (Get-NewsTask)) {
            Write-Host '没有自动任务需要删除。'
            exit 0
        }
        Write-Host '将彻底删除自动任务，之后不会再自动发帖。'
        if (-not (Confirm-Action '输入 Y 后回车删除')) {
            Write-Host '已取消。'
            exit 0
        }
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
        Write-Host '已删除自动任务。'
    }
}
