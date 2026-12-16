"""Central logging setup: rotating data/app.log + thread-safe live Qt signal bridge."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
import sys
import threading

from PySide6.QtCore import QObject, Signal

from poe2_overlay.config import DATA_DIR

LOG_FILE_PATH = DATA_DIR / "app.log"


class QtLogBridge(QObject):
    """Thread-safe bridge that emits formatted log lines to the UI Logs tab."""

    log_emitted = Signal(str)


class _QtSignalHandler(logging.Handler):
    def __init__(self, bridge: QtLogBridge) -> None:
        super().__init__()
        self._bridge = bridge

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            self._bridge.log_emitted.emit(msg)
        except Exception:
            pass


def setup_logging(bridge: QtLogBridge | None = None) -> logging.Logger:
    """Configure root poe2_overlay logger with rotating file output and optional live UI bridge."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("poe2_overlay")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    # Avoid duplicate handlers if called more than once
    logger.handlers.clear()

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
    )

    file_handler = RotatingFileHandler(
        LOG_FILE_PATH,
        maxBytes=1_000_000,
        backupCount=2,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    logger.addHandler(file_handler)

    if bridge is not None:
        qt_handler = _QtSignalHandler(bridge)
        qt_handler.setFormatter(fmt)
        logger.addHandler(qt_handler)

    # Capture uncaught main-thread & worker-thread exceptions into app.log
    def _sys_excepthook(exc_type, exc_value, exc_tb) -> None:
        logger.critical("Uncaught exception", exc_info=(exc_type, exc_value, exc_tb))
        sys.__excepthook__(exc_type, exc_value, exc_tb)

    def _thread_excepthook(args: threading.ExceptHookArgs) -> None:
        exc_info = (
            (args.exc_type, args.exc_value, args.exc_traceback)
            if args.exc_value is not None
            else False
        )
        logger.critical(
            "Uncaught thread exception in %s",
            args.thread.name if args.thread else "unknown",
            exc_info=exc_info,
        )

    sys.excepthook = _sys_excepthook
    threading.excepthook = _thread_excepthook
    return logger
