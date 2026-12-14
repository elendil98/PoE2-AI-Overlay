"""Global Win32 hotkeys (RegisterHotKey) and synthetic Ctrl+C trigger for single-key inspect."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import sys
from typing import Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget

from poe2_overlay.win32.window_utils import IS_WINDOWS, WM_HOTKEY

# Win32 RegisterHotKey modifier flags
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

# SendInput constants
INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
VK_CONTROL = 0x11
VK_C = 0x43

# Virtual-Key lookup table for common single keys
VK_MAP: dict[str, int] = {
    **{f"F{i}": 0x6F + i for i in range(1, 13)},  # F1 (0x70) .. F12 (0x7B)
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{str(d): 0x30 + d for d in range(10)},
    "SPACE": 0x20,
    "TAB": 0x09,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "PAUSE": 0x13,
}


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)

    _RegisterHotKey = _user32.RegisterHotKey
    _RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    _RegisterHotKey.restype = wintypes.BOOL

    _UnregisterHotKey = _user32.UnregisterHotKey
    _UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    _UnregisterHotKey.restype = wintypes.BOOL

    _SendInput = _user32.SendInput
    _SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    _SendInput.restype = wintypes.UINT


def parse_hotkey_string(hotkey_str: str) -> Optional[tuple[int, int]]:
    """Parse a hotkey string like 'F5' or 'Ctrl+Shift+E' into (win32_modifiers, vk_code)."""
    if not hotkey_str or not hotkey_str.strip():
        return None

    parts = [p.strip().upper() for p in hotkey_str.split("+") if p.strip()]
    if not parts:
        return None

    modifiers = MOD_NOREPEAT
    key_token = parts[-1]
    for mod in parts[:-1]:
        if mod in ("CTRL", "CONTROL"):
            modifiers |= MOD_CONTROL
        elif mod == "SHIFT":
            modifiers |= MOD_SHIFT
        elif mod == "ALT":
            modifiers |= MOD_ALT
        elif mod in ("WIN", "META"):
            modifiers |= MOD_WIN
        else:
            return None

    vk = VK_MAP.get(key_token)
    if vk is None:
        return None
    return modifiers, vk


def send_ctrl_c() -> bool:
    """Send a synthetic Ctrl+C keystroke to the active window (Path of Exile 2).

    Allows single-key inspection (e.g. F5) without replacing PoE 2's native clipboard copy.
    """
    if not IS_WINDOWS:
        return False

    events = (_INPUT * 4)()
    # 1. Ctrl down
    events[0].type = INPUT_KEYBOARD
    events[0].union.ki = _KEYBDINPUT(wVk=VK_CONTROL, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
    # 2. C down
    events[1].type = INPUT_KEYBOARD
    events[1].union.ki = _KEYBDINPUT(wVk=VK_C, wScan=0, dwFlags=0, time=0, dwExtraInfo=0)
    # 3. C up
    events[2].type = INPUT_KEYBOARD
    events[2].union.ki = _KEYBDINPUT(
        wVk=VK_C, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
    )
    # 4. Ctrl up
    events[3].type = INPUT_KEYBOARD
    events[3].union.ki = _KEYBDINPUT(
        wVk=VK_CONTROL, wScan=0, dwFlags=KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
    )

    sent = _SendInput(4, events, ctypes.sizeof(_INPUT))
    return sent == 4


class GlobalHotkeyManager(QWidget):
    """Hidden Qt widget registering Windows global hotkeys via RegisterHotKey (no hooks/admin)."""

    hotkey_triggered = Signal(str)  # emits action name e.g. "inspect_item"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._id_to_action: dict[int, str] = {}
        self._next_id: int = 100

    def register_all(self, bindings: dict[str, str]) -> dict[str, bool]:
        """Unregister previous bindings and register the given {action: hotkey_str} map."""
        self.unregister_all()
        results: dict[str, bool] = {}
        if not IS_WINDOWS:
            return {action: False for action in bindings}

        hwnd = int(self.winId())
        for action, key_str in bindings.items():
            parsed = parse_hotkey_string(key_str)
            if parsed is None:
                results[action] = False
                continue
            mods, vk = parsed
            hk_id = self._next_id
            self._next_id += 1
            ok = bool(_RegisterHotKey(hwnd, hk_id, mods, vk))
            if ok:
                self._id_to_action[hk_id] = action
            results[action] = ok
        return results

    def unregister_all(self) -> None:
        if not IS_WINDOWS:
            self._id_to_action.clear()
            return
        hwnd = int(self.winId())
        for hk_id in list(self._id_to_action.keys()):
            _UnregisterHotKey(hwnd, hk_id)
        self._id_to_action.clear()

    def nativeEvent(self, eventType, message):  # type: ignore[override]
        if IS_WINDOWS and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_HOTKEY:
                action = self._id_to_action.get(int(msg.wParam))
                if action:
                    self.hotkey_triggered.emit(action)
                    return True, 0
        return super().nativeEvent(eventType, message)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.unregister_all()
        super().closeEvent(event)
