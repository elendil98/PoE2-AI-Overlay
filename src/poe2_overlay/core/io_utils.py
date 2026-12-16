"""Atomic filesystem helpers to prevent JSON corruption on crash or power loss."""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

logger = logging.getLogger("poe2_overlay.io")


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Write text to a sibling .tmp file and atomically replace the target path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(content, encoding=encoding)
    os.replace(tmp_path, path)


def backup_corrupt_file(path: Path, reason: str = "") -> None:
    """Preserve a corrupted JSON/config file as .corrupt.bak before resetting to defaults."""
    if not path.exists():
        return
    bak_path = path.with_suffix(path.suffix + ".corrupt.bak")
    try:
        shutil.copy2(path, bak_path)
        logger.warning(
            "Backed up corrupted file %s -> %s (%s)", path.name, bak_path.name, reason or "parse error"
        )
    except OSError as exc:
        logger.warning("Could not back up corrupted file %s: %s", path, exc)
