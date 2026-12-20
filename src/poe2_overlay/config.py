"""Application configuration loaded from data/config.json and environment variables."""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv, set_key
from pydantic import BaseModel, Field

from poe2_overlay.core.io_utils import atomic_write_text, backup_corrupt_file

logger = logging.getLogger("poe2_overlay.config")

if getattr(sys, "frozen", False):
    # Standalone PyInstaller .exe: keep writable data/ and .env next to the .exe,
    # and fall back to PyInstaller's _MEIPASS bundle for static read-only assets.
    PROJECT_ROOT = Path(sys.executable).resolve().parent
    BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT))
else:
    PROJECT_ROOT = Path(__file__).resolve().parents[2]
    BUNDLE_ROOT = PROJECT_ROOT

ASSETS_DIR = (
    PROJECT_ROOT / "assets"
    if (PROJECT_ROOT / "assets").exists()
    else BUNDLE_ROOT / "assets"
)
APP_ICON_PATH = ASSETS_DIR / "app_icon.png"
CLASS_SKILLS_PATH = ASSETS_DIR / "poe2_class_skills.json"
DATA_DIR = PROJECT_ROOT / "data"
LOGS_DIR = PROJECT_ROOT / "logs"
ANOMALIES_LOG_PATH = LOGS_DIR / "eval_anomalies.jsonl"
SCAN_HISTORY_PATH = LOGS_DIR / "scan_history.jsonl"
GEMINI_MODELS_CACHE_PATH = DATA_DIR / "gemini_models_cache.json"
BUNDLED_DATA_DIR = BUNDLE_ROOT / "data"
DEFAULT_CONFIG_PATH = DATA_DIR / "config.json"
ENV_FILE_PATH = PROJECT_ROOT / ".env"

load_dotenv(ENV_FILE_PATH)


def load_class_skills() -> dict[str, list[str]]:
    """Load the local PoE 2 core skills catalog grouped by base class."""
    if CLASS_SKILLS_PATH.exists():
        try:
            raw = json.loads(CLASS_SKILLS_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {
                    str(k): [str(s) for s in v if str(s).strip()]
                    for k, v in raw.items()
                    if isinstance(v, list)
                }
        except Exception as exc:
            logger.warning("Failed to load class skills catalog %s: %s", CLASS_SKILLS_PATH, exc)
    return {}


def get_gemini_api_key() -> str:
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key and ENV_FILE_PATH.exists():
        # Re-read .env next to the executable if os.environ was cleared or not yet populated.
        load_dotenv(ENV_FILE_PATH, override=False)
        key = os.environ.get("GEMINI_API_KEY", "").strip()
    return key


def save_gemini_api_key(api_key: str) -> None:
    cleaned = api_key.strip()
    os.environ["GEMINI_API_KEY"] = cleaned
    ENV_FILE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not ENV_FILE_PATH.exists():
        ENV_FILE_PATH.write_text("", encoding="utf-8")
    set_key(str(ENV_FILE_PATH), "GEMINI_API_KEY", cleaned)


class AIConfig(BaseModel):
    provider: Literal["gemini", "openai", "ollama"] = "gemini"
    model: str = "gemini-3.5-flash-lite"
    ollama_base_url: str = "http://localhost:11434/v1"
    timeout_seconds: float = 12.0


class OverlayConfig(BaseModel):
    popup_position: Literal["top_right", "top_left", "near_cursor"] = "top_right"
    margin_x: int = 24
    margin_y: int = 24
    popup_width: int = 390
    auto_hide_ms: int = 8000
    opacity: float = Field(default=0.96, ge=0.4, le=1.0)
    window_opacity: float = Field(default=0.96, ge=0.45, le=1.0)
    window_width: int = 1180
    window_height: int = 760
    open_window_on_startup: bool = True


class HotkeyConfig(BaseModel):
    # Single-key F-key defaults — zero Alt conflicts with PoE 2 or Steam Input.
    inspect_item: str = "F5"
    mark_equipped: str = "F6"
    toggle_window: str = "F7"
    sync_build: str = "F8"
    toggle_hud: str = "F9"


class AppConfig(BaseModel):
    active_profile: str = "default"
    dev_mode: bool = False  # If True, triggers even when PoE 2 is not the foreground window
    ai_judge_enabled: bool = False  # Legacy flag (True when ai_judge_mode == "live")
    ai_judge_mode: Literal["off", "recorder", "live"] = "off"
    ai_judge_model: str = "gemini-3.5-flash"
    poe2_log_path: str = ""  # Optional manual path to PoE 2 Client.txt (auto-detected if blank)
    poeninja_profile_url: str = ""  # e.g. https://poe.ninja/poe2/profile/<acc>/<league>/character/<char>
    poeninja_auto_sync: bool = False
    poeninja_sync_interval_minutes: int = Field(default=10, ge=5, le=180)
    ggg_account_name: str = ""
    ggg_character_name: str = ""
    ggg_auto_sync: bool = False
    poe2_process_names: list[str] = Field(
        default_factory=lambda: [
            "PathOfExileSteam.exe",
            "PathOfExile.exe",
            "PathOfExile_x64Steam.exe",
            "PathOfExile_x64.exe",
        ]
    )
    ai: AIConfig = Field(default_factory=AIConfig)
    overlay: OverlayConfig = Field(default_factory=OverlayConfig)
    hotkeys: HotkeyConfig = Field(default_factory=HotkeyConfig)

    @classmethod
    def load(cls, path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
        if path.exists():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                cfg = cls.model_validate(raw)
                # Auto-migrate deprecated gemini-2.5-* defaults to gemini-3.5-flash-lite
                if cfg.ai.provider == "gemini" and cfg.ai.model.startswith("gemini-2.5"):
                    cfg.ai.model = "gemini-3.5-flash-lite"
                    cfg.save(path)
                return cfg
            except Exception as exc:
                backup_corrupt_file(path, str(exc))
        cfg = cls()
        cfg.save(path)
        return cfg

    def save(self, path: Path = DEFAULT_CONFIG_PATH) -> None:
        atomic_write_text(path, self.model_dump_json(indent=2))
