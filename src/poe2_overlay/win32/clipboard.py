"""Event-driven Windows clipboard monitor using AddClipboardFormatListener (zero polling)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import time
from typing import Iterable

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QApplication, QWidget

from poe2_overlay.core.item_parser import (
    compute_item_hash,
    is_poe2_item_text,
    normalize_clipboard_text,
)
from poe2_overlay.win32.window_utils import (
    IS_WINDOWS,
    WM_CLIPBOARDUPDATE,
    is_poe2_foreground,
)

if IS_WINDOWS:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _AddClipboardFormatListener = _user32.AddClipboardFormatListener
    _AddClipboardFormatListener.argtypes = [wintypes.HWND]
    _AddClipboardFormatListener.restype = wintypes.BOOL

    _RemoveClipboardFormatListener = _user32.RemoveClipboardFormatListener
    _RemoveClipboardFormatListener.argtypes = [wintypes.HWND]
    _RemoveClipboardFormatListener.restype = wintypes.BOOL


class ClipboardMonitor(QWidget):
    """Hidden native Qt widget that receives WM_CLIPBOARDUPDATE without polling or Ctrl+C hooks."""

    item_copied = Signal(str)

    def __init__(
        self,
        allowed_process_names: Iterable[str],
        dev_mode: bool = False,
        debounce_ms: int = 35,
        dedup_window_s: float = 0.45,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._allowed_processes = list(allowed_process_names)
        self._dev_mode = dev_mode
        self._debounce_ms = debounce_ms
        self._dedup_window_s = dedup_window_s

        self._last_hash: str = ""
        self._last_emit_time: float = 0.0
        self._retry_count: int = 0
        self._registered: bool = False

        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.timeout.connect(self._read_clipboard)

    def set_dev_mode(self, enabled: bool) -> None:
        self._dev_mode = enabled

    def start(self) -> bool:
        """Register native Windows clipboard listener on this hidden widget's HWND."""
        if not IS_WINDOWS or self._registered:
            return self._registered
        hwnd = int(self.winId())
        if hwnd and _AddClipboardFormatListener(hwnd):
            self._registered = True
        return self._registered

    def stop(self) -> None:
        """Unregister native Windows clipboard listener."""
        if IS_WINDOWS and self._registered:
            hwnd = int(self.winId())
            if hwnd:
                _RemoveClipboardFormatListener(hwnd)
            self._registered = False

    def nativeEvent(self, eventType, message):  # type: ignore[override]
        if IS_WINDOWS and eventType in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == WM_CLIPBOARDUPDATE:
                self._retry_count = 0
                self._debounce_timer.start(self._debounce_ms)
        return super().nativeEvent(eventType, message)

    def _read_clipboard(self) -> None:
        if not self._dev_mode and not is_poe2_foreground(self._allowed_processes):
            return

        clipboard = QApplication.clipboard()
        if clipboard is None:
            return

        text = clipboard.text()
        if not text:
            # Handle brief OpenClipboard contention while PoE 2 finishes writing
            if self._retry_count < 3:
                self._retry_count += 1
                self._debounce_timer.start(20)
            return

        if not is_poe2_item_text(text):
            return

        normalized = normalize_clipboard_text(text)
        item_hash = compute_item_hash(normalized)
        now = time.monotonic()

        if item_hash == self._last_hash and (now - self._last_emit_time) < self._dedup_window_s:
            return

        self._last_hash = item_hash
        self._last_emit_time = now
        self.item_copied.emit(normalized)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self.stop()
        super().closeEvent(event)
