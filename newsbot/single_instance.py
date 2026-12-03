"""One window per login session. A second launch brings that window forward."""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

ERROR_ALREADY_EXISTS = 183
WAIT_OBJECT_0 = 0
SW_SHOW = 5
SW_RESTORE = 9

_kernel32 = None
_user32 = None


def _libraries():
    global _kernel32, _user32
    if _kernel32 is None:
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        _user32 = ctypes.WinDLL("user32", use_last_error=True)
        _kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        _kernel32.CreateMutexW.restype = wintypes.HANDLE
        _kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
        _kernel32.CreateEventW.restype = wintypes.HANDLE
        _kernel32.SetEvent.argtypes = [wintypes.HANDLE]
        _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        _kernel32.WaitForSingleObject.restype = wintypes.DWORD
        _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        _kernel32.Sleep.argtypes = [wintypes.DWORD]
        _kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        _user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        _user32.FindWindowW.restype = wintypes.HWND
        _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        _user32.IsIconic.argtypes = [wintypes.HWND]
        _user32.IsWindowVisible.argtypes = [wintypes.HWND]
        _user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        _user32.BringWindowToTop.argtypes = [wintypes.HWND]
        _user32.GetForegroundWindow.restype = wintypes.HWND
        _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        _user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    return _kernel32, _user32


class SingleInstance:
    def __init__(self, name: str) -> None:
        self.primary = True
        self._mutex = None
        self._event = None
        if sys.platform != "win32":
            return
        kernel32, _user32 = _libraries()
        self._mutex = kernel32.CreateMutexW(None, False, f"Local\\{name}.SingleInstance")
        already_running = ctypes.get_last_error() == ERROR_ALREADY_EXISTS
        self._event = kernel32.CreateEventW(None, False, False, f"Local\\{name}.Activate")
        self.primary = not already_running

    def signal(self) -> None:
        if self._event is None:
            return
        kernel32, _user32 = _libraries()
        kernel32.SetEvent(self._event)

    def request_focus(self, title: str) -> None:
        if sys.platform != "win32":
            return
        self.signal()
        kernel32, user32 = _libraries()
        found = 0
        for _ in range(25):
            hwnd = user32.FindWindowW(None, title)
            if hwnd:
                found = hwnd
                if user32.IsWindowVisible(hwnd):
                    break
            kernel32.Sleep(40)
        if found:
            _bring_forward(found)

    def was_requested(self) -> bool:
        if self._event is None:
            return False
        kernel32, _user32 = _libraries()
        return kernel32.WaitForSingleObject(self._event, 0) == WAIT_OBJECT_0

    def close(self) -> None:
        if sys.platform != "win32":
            return
        kernel32, _user32 = _libraries()
        if self._mutex:
            kernel32.CloseHandle(self._mutex)
            self._mutex = None
        if self._event:
            kernel32.CloseHandle(self._event)
            self._event = None


def _bring_forward(hwnd: int) -> None:
    kernel32, user32 = _libraries()
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    user32.ShowWindow(hwnd, SW_SHOW)
    foreground = user32.GetForegroundWindow()
    current = kernel32.GetCurrentThreadId()
    target = user32.GetWindowThreadProcessId(hwnd, None)
    fore_thread = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    if fore_thread:
        user32.AttachThreadInput(current, fore_thread, True)
    if target:
        user32.AttachThreadInput(current, target, True)
    user32.BringWindowToTop(hwnd)
    user32.SetForegroundWindow(hwnd)
    if target:
        user32.AttachThreadInput(current, target, False)
    if fore_thread:
        user32.AttachThreadInput(current, fore_thread, False)
