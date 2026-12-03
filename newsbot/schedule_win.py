from __future__ import annotations

import subprocess
import sys
from datetime import datetime

from newsbot.paths import app_dir

TASK_NAME = "WorldNewsToX"


def supported() -> bool:
    return sys.platform == "win32"


_STATUS_LABELS = {
    "missing": "未设置",
    "Ready": "已启用，到点会自动执行",
    "Running": "正在执行",
    "Disabled": "已暂停",
    "Queued": "排队中",
}


def task_snapshot() -> tuple[str, datetime | None]:
    """Return the task state and its next run. Paused and missing tasks have no next run."""
    if not supported():
        return "unsupported", None
    result = _powershell(
        f"$task = Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue; "
        "if (-not $task) { 'missing' } else { "
        f"$next = (Get-ScheduledTaskInfo -TaskName '{TASK_NAME}').NextRunTime.ToString('o'); "
        "$task.State.ToString() + '|' + $next }"
    )
    if not result:
        return "unknown", None
    if result == "missing":
        return "missing", None
    state, _, raw_next = result.partition("|")
    if state == "Disabled":
        return state, None
    try:
        parsed = datetime.fromisoformat(raw_next)
    except ValueError:
        return state or "unknown", None
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return state, parsed


def status_text(state: str) -> str:
    if state == "unsupported":
        return "自动运行目前只在 Windows 里设置。"
    if state == "unknown":
        return "读不到任务状态。"
    return _STATUS_LABELS.get(state, state)


def task_status() -> str:
    state, _next = task_snapshot()
    return status_text(state)


def next_task_run() -> datetime | None:
    """Next time the automatic task will wake, or None when it is missing or paused."""
    _state, nxt = task_snapshot()
    return nxt


def install_task() -> str:
    if not supported():
        return "自动运行目前只在 Windows 里设置。"
    program, argument = _launch_command()
    work = str(app_dir())
    script = f"""
$action = New-ScheduledTaskAction -Execute {_ps(program)} -Argument {_ps(argument)} -WorkingDirectory {_ps(work)}
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Days 9999)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName '{TASK_NAME}' -Action $action -Trigger $trigger -Settings $settings -Description 'Repost a watched account or send one world news item each hour.' -Force | Out-Null
"""
    error = _powershell(script, allow_empty=True)
    if error is None:
        return "没有设好。请确认当前 Windows 用户可以创建计划任务。"
    from newsbot.pipeline import post_interval_minutes

    minutes = post_interval_minutes()
    return f"已开始自动运行。大约 2 分钟后第一次执行，之后每 {minutes} 分钟发一条。关掉窗口会暂停自动发布。"


def set_enabled(enabled: bool) -> str:
    if not supported():
        return "自动运行目前只在 Windows 里设置。"
    verb = "Enable" if enabled else "Disable"
    done = "已恢复自动运行。" if enabled else "已暂停自动运行。任务还留着。"
    missing = _powershell(
        f"$task = Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue; "
        f"if (-not $task) {{ 'missing' }} else {{ {verb}-ScheduledTask -TaskName '{TASK_NAME}' | Out-Null; 'ok' }}"
    )
    if missing == "missing":
        return "还没有自动任务。"
    if missing is None:
        return "操作没有完成。"
    return done


def remove_task() -> str:
    if not supported():
        return "自动运行目前只在 Windows 里设置。"
    result = _powershell(
        f"$task = Get-ScheduledTask -TaskName '{TASK_NAME}' -ErrorAction SilentlyContinue; "
        f"if (-not $task) {{ 'missing' }} else {{ Unregister-ScheduledTask -TaskName '{TASK_NAME}' -Confirm:$false; 'ok' }}"
    )
    if result == "missing":
        return "没有自动任务需要删除。"
    if result is None:
        return "删除没有完成。"
    return "已删除自动任务。"


def _launch_command() -> tuple[str, str]:
    if getattr(sys, "frozen", False):
        return sys.executable, "auto"
    return sys.executable, "-m newsbot auto"


def _ps(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _powershell(script: str, allow_empty: bool = False) -> str | None:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; " + script,
        ],
        capture_output=True,
        creationflags=flags,
        timeout=60,
        check=False,
    )
    if completed.returncode != 0:
        return None
    lines = [line.strip() for line in _decode(completed.stdout).splitlines() if line.strip()]
    text = lines[-1] if lines else ""
    if not text and not allow_empty:
        return None
    return text


def _decode(data: bytes) -> str:
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    if b"\x00" in data[:40]:
        return data.decode("utf-16-le", errors="replace")
    for encoding in ("utf-8", "gbk"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")
