"""Windows notification-area icon for the FeiGeNews window."""

from __future__ import annotations

import ctypes
import struct
import tempfile
from ctypes import wintypes
from pathlib import Path

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32
kernel32 = ctypes.windll.kernel32

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
WM_USER = 0x0400
WM_TRAY = WM_USER + 20
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_NULL = 0x0000
WM_DESTROY = 0x0002
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
MF_STRING = 0x00000000
TPM_RIGHTALIGN = 0x0008
TPM_BOTTOMALIGN = 0x0020
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100
PM_REMOVE = 0x0001
CMD_OPEN = 1
CMD_EXIT = 2

user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
user32.RegisterClassW.argtypes = [ctypes.c_void_p]
user32.RegisterClassW.restype = wintypes.ATOM
user32.LoadImageW.restype = wintypes.HICON
user32.LoadImageW.argtypes = [
    wintypes.HINSTANCE,
    wintypes.LPCWSTR,
    wintypes.UINT,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.UINT,
]
user32.LoadIconW.restype = wintypes.HICON
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.c_void_p]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class _NotifyIconData(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


class _WndClass(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


class _Point(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class _Msg(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", _Point),
    ]


def _icon_file(size: int = 32) -> Path:
    radius = size * 0.42
    center = (size - 1) / 2
    rows: list[bytes] = []
    for y in range(size - 1, -1, -1):
        row = bytearray()
        for x in range(size):
            dx = x - center
            dy = y - center
            if dx * dx + dy * dy <= radius * radius:
                row += b"\xc4\x7a\x1d\xff"
            else:
                row += b"\x00\x00\x00\x00"
        rows.append(bytes(row))
    xor = b"".join(rows)
    mask_stride = ((size + 31) // 32) * 4
    image = xor + bytes(mask_stride * size)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(image), 0, 0, 0, 0)
    dib = header + image
    entry = struct.pack("<BBBBHHII", size, size, 0, 0, 1, 32, len(dib), 22)
    payload = struct.pack("<HHH", 0, 1, 1) + entry + dib
    handle = tempfile.NamedTemporaryFile(suffix=".ico", delete=False)
    handle.write(payload)
    handle.close()
    return Path(handle.name)


class TrayIcon:
    def __init__(self, on_open, on_exit) -> None:
        self._on_open = on_open
        self._on_exit = on_exit
        self._hwnd: wintypes.HWND | int = 0
        self._icon: wintypes.HICON | int = 0
        self._own_icon = False
        self._added = False
        self._pending = ""
        self._proc = WNDPROC(self._window_proc)
        self._class_name = ctypes.create_unicode_buffer("FeiGeNewsTrayWindow")

    def show(self) -> bool:
        if not self._hwnd:
            if not self._create_window():
                return False
        if not self._icon:
            self._icon = self._load_icon()
        data = self._data()
        added = shell32.Shell_NotifyIconW(NIM_ADD if not self._added else NIM_MODIFY, ctypes.byref(data))
        if not added and not self._added:
            return False
        self._added = True
        return True

    def remove(self) -> None:
        if self._added and self._hwnd:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data()))
            self._added = False
        if self._icon and self._own_icon:
            user32.DestroyIcon(self._icon)
        self._icon = 0
        self._own_icon = False
        if self._hwnd:
            user32.DestroyWindow(self._hwnd)
            self._hwnd = 0

    def pump(self) -> None:
        if not self._hwnd:
            return
        message = _Msg()
        while user32.PeekMessageW(ctypes.byref(message), self._hwnd, 0, 0, PM_REMOVE):
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))

    def take_pending(self) -> str:
        action = self._pending
        self._pending = ""
        return action

    def _create_window(self) -> bool:
        instance = kernel32.GetModuleHandleW(None)
        window_class = _WndClass()
        window_class.lpfnWndProc = self._proc
        window_class.hInstance = instance
        window_class.lpszClassName = ctypes.cast(self._class_name, wintypes.LPCWSTR)
        atom = user32.RegisterClassW(ctypes.byref(window_class))
        if not atom and kernel32.GetLastError() not in (0, 1410):
            return False
        self._hwnd = user32.CreateWindowExW(
            0, ctypes.cast(self._class_name, wintypes.LPCWSTR), "FeiGeNews", 0, 0, 0, 0, 0, 0, 0, instance, None
        )
        return bool(self._hwnd)

    def _load_icon(self) -> int:
        path = _icon_file()
        try:
            icon = user32.LoadImageW(None, str(path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE)
        finally:
            path.unlink(missing_ok=True)
        if icon:
            self._own_icon = True
            return icon
        return user32.LoadIconW(None, 32512)

    def _data(self) -> _NotifyIconData:
        data = _NotifyIconData()
        data.cbSize = ctypes.sizeof(_NotifyIconData)
        data.hWnd = self._hwnd
        data.uID = 1
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        data.uCallbackMessage = WM_TRAY
        data.hIcon = self._icon
        data.szTip = "FeiGeNews"
        return data

    def _window_proc(self, hwnd, msg, wparam, lparam):
        if msg == WM_TRAY:
            if lparam in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                self._pending = "open"
            elif lparam == WM_RBUTTONUP:
                self._popup()
            return 0
        if msg == WM_DESTROY:
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _popup(self) -> None:
        menu = user32.CreatePopupMenu()
        user32.AppendMenuW(menu, MF_STRING, CMD_OPEN, "显示窗口")
        user32.AppendMenuW(menu, MF_STRING, CMD_EXIT, "退出")
        point = _Point()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(self._hwnd)
        command = user32.TrackPopupMenu(
            menu,
            TPM_RIGHTALIGN | TPM_BOTTOMALIGN | TPM_NONOTIFY | TPM_RETURNCMD,
            point.x,
            point.y,
            0,
            self._hwnd,
            None,
        )
        user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        if command == CMD_OPEN:
            self._pending = "open"
        elif command == CMD_EXIT:
            self._pending = "exit"
