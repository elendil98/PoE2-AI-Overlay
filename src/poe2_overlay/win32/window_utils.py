"""Win32 window styling (no-focus, topmost, click-through) and foreground process detection."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys
from typing import Optional
from collections.abc import Iterable

# Window Messages
WM_MOUSEACTIVATE = 0x0021
WM_CLIPBOARDUPDATE = 0x031D
WM_HOTKEY = 0x0312
MA_NOACTIVATE = 3

# Extended Window Styles
GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000

# ShowWindow / SetWindowPos flags
SW_SHOWNOACTIVATE = 4
HWND_TOPMOST = -1
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

IS_WINDOWS = sys.platform == "win32"

if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _is_64bit = ctypes.sizeof(ctypes.c_void_p) == 8
    LONG_PTR = ctypes.c_ssize_t

    _GetWindowLongPtrW = (
        _user32.GetWindowLongPtrW if _is_64bit else _user32.GetWindowLongW
    )
    _GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _GetWindowLongPtrW.restype = LONG_PTR

    _SetWindowLongPtrW = (
        _user32.SetWindowLongPtrW if _is_64bit else _user32.SetWindowLongW
    )
    _SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]
    _SetWindowLongPtrW.restype = LONG_PTR

    _SetWindowPos = _user32.SetWindowPos
    _SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _SetWindowPos.restype = wintypes.BOOL

    _ShowWindow = _user32.ShowWindow
    _ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _ShowWindow.restype = wintypes.BOOL

    _GetForegroundWindow = _user32.GetForegroundWindow
    _GetForegroundWindow.argtypes = []
    _GetForegroundWindow.restype = wintypes.HWND

    _GetWindowThreadProcessId = _user32.GetWindowThreadProcessId
    _GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _GetWindowThreadProcessId.restype = wintypes.DWORD

    _OpenProcess = _kernel32.OpenProcess
    _OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _OpenProcess.restype = wintypes.HANDLE

    _QueryFullProcessImageNameW = _kernel32.QueryFullProcessImageNameW
    _QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _QueryFullProcessImageNameW.restype = wintypes.BOOL

    _CloseHandle = _kernel32.CloseHandle
    _CloseHandle.argtypes = [wintypes.HANDLE]
    _CloseHandle.restype = wintypes.BOOL


def apply_no_activate_overlay_styles(hwnd: int, click_through: bool = False) -> None:
    """Apply WS_EX_NOACTIVATE + WS_EX_TOOLWINDOW + WS_EX_TOPMOST to a native HWND.

    Guarantees that showing or clicking the overlay never steals focus from Path of Exile 2.
    """
    if not IS_WINDOWS or not hwnd:
        return

    ex_style = _GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    ex_style |= WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
    if click_through:
        ex_style |= WS_EX_TRANSPARENT
    else:
        ex_style &= ~WS_EX_TRANSPARENT

    _SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex_style)
    _SetWindowPos(
        hwnd,
        HWND_TOPMOST,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )


def show_window_no_activate(hwnd: int) -> None:
    """Show and raise window to topmost without activating or stealing keyboard/controller focus."""
    if not IS_WINDOWS or not hwnd:
        return
    _ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    _SetWindowPos(
        hwnd,
        HWND_TOPMOST,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
    )


def get_foreground_process_name() -> Optional[str]:
    """Return the executable basename (e.g. 'PathOfExileSteam.exe') of the foreground window."""
    if not IS_WINDOWS:
        return None

    hwnd = _GetForegroundWindow()
    if not hwnd:
        return None

    pid = wintypes.DWORD(0)
    _GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return None

    h_proc = _OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not h_proc:
        return None

    try:
        buf_len = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(buf_len.value)
        if _QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(buf_len)):
            return os.path.basename(buf.value)
        return None
    finally:
        _CloseHandle(h_proc)


def is_poe2_foreground(allowed_process_names: Iterable[str]) -> bool:
    """Check if Path of Exile 2 is currently the active foreground window."""
    proc = get_foreground_process_name()
    if not proc:
        return False
    proc_lower = proc.lower()
    return any(proc_lower == name.lower() for name in allowed_process_names)
