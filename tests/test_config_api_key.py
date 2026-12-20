"""Regression tests for GEMINI_API_KEY runtime sync and .env reload."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from poe2_overlay import config as cfg_mod


def test_save_and_reload_gemini_api_key_without_preexisting_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / "nested" / ".env"
    monkeypatch.setattr(cfg_mod, "ENV_FILE_PATH", env_file)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    assert cfg_mod.get_gemini_api_key() == ""

    cfg_mod.save_gemini_api_key("  AIzaTestKey12345  ")
    assert os.environ["GEMINI_API_KEY"] == "AIzaTestKey12345"
    assert env_file.exists()
    assert cfg_mod.get_gemini_api_key() == "AIzaTestKey12345"

    # Simulate fresh process / cleared os.environ: get_gemini_api_key re-reads .env
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    assert cfg_mod.get_gemini_api_key() == "AIzaTestKey12345"


def test_main_window_resolve_gemini_api_key_reads_settings_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QLineEdit

    from poe2_overlay.ui.main_window import AdvisorMainWindow

    monkeypatch.setattr(cfg_mod, "ENV_FILE_PATH", tmp_path / ".env")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    app = QApplication.instance() or QApplication([])
    assert app is not None

    class _DummyWindow:
        def __init__(self) -> None:
            self._gemini_key_edit = QLineEdit("  AIzaUnsavedUiKey999  ")

    dummy = _DummyWindow()
    resolved = AdvisorMainWindow._resolve_gemini_api_key(dummy)  # type: ignore[arg-type]
    assert resolved == "AIzaUnsavedUiKey999"
