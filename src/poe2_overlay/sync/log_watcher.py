"""Read-only Path of Exile 2 Client.txt log watcher (level, zone, area level, deaths — zero memory reading)."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QTimer, Signal

logger = logging.getLogger("poe2_overlay.log_watcher")

_LEVEL_RE = re.compile(r"\]\s*:\s*(.+?)\s+\(([^)]+)\)\s+is now level\s+(\d+)")
_AREA_RE = re.compile(r"\]\s*:\s*You have entered\s+(.+?)\.")
_GEN_RE = re.compile(r'Generating level\s+(\d+)\s+area\s+"([^"]+)"')
_SLAIN_RE = re.compile(r"\]\s*:\s*(.+?)\s+has been slain\.")


def candidate_poe2_log_paths(saved_path: str = "") -> list[Path]:
    """Discover PoE 2 Client.txt across Steam libraries, GGG standalone, and Documents."""
    candidates: list[Path] = []
    if saved_path:
        p = Path(saved_path)
        if p.is_file():
            candidates.append(p)

    roots: list[Path] = []
    # 1. Steam default paths + libraryfolders.vdf
    for steam_root in (
        Path(r"C:\Program Files (x86)\Steam"),
        Path(r"C:\Program Files\Steam"),
    ):
        vdf = steam_root / "steamapps" / "libraryfolders.vdf"
        if vdf.is_file():
            try:
                txt = vdf.read_text(encoding="utf-8", errors="ignore")
                for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                    lib = Path(m.group(1).replace("\\\\", "\\"))
                    roots.append(lib / "steamapps" / "common" / "Path of Exile 2")
            except OSError:
                pass
        roots.append(steam_root / "steamapps" / "common" / "Path of Exile 2")

    # 2. Common drives & GGG standalone installs
    for drive in ("C:", "D:", "E:", "F:", "G:"):
        roots.append(Path(f"{drive}\\SteamLibrary\\steamapps\\common\\Path of Exile 2"))
        roots.append(Path(f"{drive}\\Games\\Path of Exile 2"))
    roots.append(Path(r"C:\Program Files (x86)\Grinding Gear Games\Path of Exile 2"))
    roots.append(Path(r"C:\Program Files\Grinding Gear Games\Path of Exile 2"))
    roots.append(Path.home() / "Documents" / "My Games" / "Path of Exile 2")

    seen: set[str] = set()
    for root in roots:
        log_dir = root / "logs"
        if not log_dir.is_dir():
            continue
        for fname in ("Client.txt", "KakaoClient.txt"):
            fpath = log_dir / fname
            key = str(fpath).lower()
            if key not in seen and fpath.is_file():
                seen.add(key)
                candidates.append(fpath)

    return candidates


def find_poe2_log(saved_path: str = "") -> Optional[Path]:
    """Return the most recently modified PoE 2 Client.txt, or None if not found."""
    paths = candidate_poe2_log_paths(saved_path)
    if not paths:
        return None
    return max(paths, key=lambda p: p.stat().st_mtime)


def _scan_back_tail(log_path: Path, max_bytes: int = 16 * 1024 * 1024) -> str:
    """Read up to max_bytes from the end of a potentially huge Client.txt safely."""
    size = log_path.stat().st_size
    read_size = min(size, max_bytes)
    with log_path.open("rb") as f:
        f.seek(max(0, size - read_size))
        return f.read(read_size).decode("utf-8", errors="ignore")


@dataclass
class LiveSessionState:
    log_path: Optional[Path] = None
    char_name: str = ""
    char_class: str = ""
    level: int = 0
    current_zone: str = ""
    area_level: int = 0
    deaths_total: int = 0
    deaths_in_zone: int = 0


def parse_log_chunk(text: str) -> list[tuple]:
    """Parse PoE 2 Client.txt lines into typed event tuples."""
    events: list[tuple] = []
    for line in text.splitlines():
        if m := _GEN_RE.search(line):
            events.append(("area_level", int(m.group(1)), m.group(2)))
        elif m := _AREA_RE.search(line):
            events.append(("area", m.group(1).strip()))
        elif m := _LEVEL_RE.search(line):
            events.append(("level", m.group(1).strip(), m.group(2).strip(), int(m.group(3))))
        elif m := _SLAIN_RE.search(line):
            events.append(("death", m.group(1).strip()))
    return events


class ClientLogWatcher(QObject):
    """Non-intrusive Qt timer-based tailer for PoE 2 Client.txt."""

    level_updated = Signal(str, str, int)  # (char_name, char_class, level)
    zone_changed = Signal(str, int)  # (area_name, area_level)
    player_died = Signal(str, int)  # (area_name, deaths_in_zone)

    def __init__(self, saved_path: str = "", poll_ms: int = 2500, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._saved_path = saved_path
        self._poll_ms = poll_ms
        self._offset: int = 0
        self.state = LiveSessionState()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)

    def start(self, saved_path: Optional[str] = None) -> Optional[Path]:
        if saved_path is not None:
            self._saved_path = saved_path
        path = find_poe2_log(self._saved_path)
        self.state.log_path = path
        if path is None:
            logger.info("PoE 2 Client.txt not found (live zone/level sync inactive).")
            return None

        self._initial_scan(path)
        self._timer.start(self._poll_ms)
        logger.info(
            "Watching PoE 2 Client.txt: %s (zone=%s, area_lvl=%d, char_lvl=%d)",
            path,
            self.state.current_zone or "—",
            self.state.area_level,
            self.state.level,
        )
        return path

    def stop(self) -> None:
        self._timer.stop()

    def _initial_scan(self, path: Path) -> None:
        try:
            self._offset = path.stat().st_size
            tail = _scan_back_tail(path, max_bytes=8 * 1024 * 1024)
            for ev in parse_log_chunk(tail):
                if ev[0] == "area_level":
                    self.state.area_level = ev[1]
                elif ev[0] == "area":
                    self.state.current_zone = ev[1]
                elif ev[0] == "level":
                    self.state.char_name, self.state.char_class, self.state.level = ev[1], ev[2], ev[3]
        except OSError as exc:
            logger.warning("Client.txt initial scan error: %s", exc)

    def _poll(self) -> None:
        path = self.state.log_path
        if path is None:
            return
        try:
            if not path.is_file():
                return
            size = path.stat().st_size
            if size < self._offset:
                # Log was rotated/truncated
                self._offset = 0
            if size == self._offset:
                return
            read_len = min(size - self._offset, 2 * 1024 * 1024)
            with path.open("rb") as f:
                f.seek(self._offset)
                raw = f.read(read_len)
            last_nl = raw.rfind(b"\n")
            if last_nl == -1:
                return
            complete = raw[: last_nl + 1]
            self._offset += len(complete)
            text = complete.decode("utf-8", errors="ignore")
            self._process_events(parse_log_chunk(text))
        except OSError:
            pass

    def _process_events(self, events: list[tuple]) -> None:
        for ev in events:
            kind = ev[0]
            if kind == "area_level":
                self.state.area_level = ev[1]
            elif kind == "area":
                zone = ev[1]
                if zone != self.state.current_zone:
                    self.state.deaths_in_zone = 0
                self.state.current_zone = zone
                self.zone_changed.emit(zone, self.state.area_level)
            elif kind == "level":
                self.state.char_name, self.state.char_class, self.state.level = ev[1], ev[2], ev[3]
                self.level_updated.emit(ev[1], ev[2], ev[3])
            elif kind == "death":
                self.state.deaths_total += 1
                self.state.deaths_in_zone += 1
                self.player_died.emit(self.state.current_zone or "Unknown", self.state.deaths_in_zone)


class AutoSyncTrigger:
    """Debounced, rate-limit-aware trigger for silent GGG API syncs from Client.txt events.

    - Level-up (`is now level ...`) schedules a sync after `level_up_debounce_seconds` (15-20s).
    - Zone change (`You have entered ...`) triggers a sync if >= `zone_change_cooldown_seconds`
      (60-90s) have elapsed since the last successful sync.
    - Always enforces `min_sync_interval_seconds` (>= 30s) to respect GGGPublicClient limits.
    """

    def __init__(
        self,
        *,
        level_up_debounce_seconds: float = 18.0,
        zone_change_cooldown_seconds: float = 75.0,
        min_sync_interval_seconds: float = 30.0,
        active_character_name: str = "",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.level_up_debounce_seconds = max(0.0, float(level_up_debounce_seconds))
        self.zone_change_cooldown_seconds = max(0.0, float(zone_change_cooldown_seconds))
        self.min_sync_interval_seconds = max(30.0, float(min_sync_interval_seconds))
        self.active_character_name = active_character_name.strip()
        self._clock = clock
        self._pending_due_at: Optional[float] = None
        self._pending_reason: str = ""
        self._last_sync_success_at: Optional[float] = None
        self._last_sync_attempt_at: Optional[float] = None

    def set_active_character(self, character_name: str) -> None:
        self.active_character_name = character_name.strip()

    def _matches_active_character(self, char_name: str) -> bool:
        if not self.active_character_name or not char_name.strip():
            return True
        return char_name.strip().lower() == self.active_character_name.lower()

    def on_level_up(self, char_name: str = "") -> bool:
        """Schedule a debounced sync on character level-up. Returns True if scheduled."""
        if not self._matches_active_character(char_name):
            return False
        now = self._clock()
        due = now + self.level_up_debounce_seconds
        if self._last_sync_attempt_at is not None:
            min_due = self._last_sync_attempt_at + self.min_sync_interval_seconds
            if due < min_due:
                due = min_due
        self._pending_due_at = due
        self._pending_reason = "level_up"
        return True

    def on_zone_change(self) -> bool:
        """Trigger a sync on zone change if >= zone_change_cooldown since last successful sync."""
        now = self._clock()
        if (
            self._last_sync_success_at is not None
            and (now - self._last_sync_success_at) < self.zone_change_cooldown_seconds
        ):
            return False
        if (
            self._last_sync_attempt_at is not None
            and (now - self._last_sync_attempt_at) < self.min_sync_interval_seconds
        ):
            return False
        # Do not overwrite an earlier pending level-up sync with a later one
        if self._pending_due_at is not None and self._pending_reason == "level_up":
            return False
        self._pending_due_at = now
        self._pending_reason = "zone_change"
        return True

    def poll_due(self) -> Optional[str]:
        """If a sync is due right now, consume the pending trigger and return its reason."""
        if self._pending_due_at is None:
            return None
        now = self._clock()
        if now < self._pending_due_at:
            return None
        if (
            self._last_sync_attempt_at is not None
            and (now - self._last_sync_attempt_at) < self.min_sync_interval_seconds
        ):
            self._pending_due_at = self._last_sync_attempt_at + self.min_sync_interval_seconds
            return None
        reason = self._pending_reason or "auto"
        self._pending_due_at = None
        self._pending_reason = ""
        self._last_sync_attempt_at = now
        return reason

    def mark_sync_started(self) -> None:
        self._last_sync_attempt_at = self._clock()

    def mark_sync_completed(self, *, success: bool) -> None:
        now = self._clock()
        self._last_sync_attempt_at = now
        if success:
            self._last_sync_success_at = now

    @property
    def last_sync_success_at(self) -> Optional[float]:
        return self._last_sync_success_at

    @property
    def pending_reason(self) -> str:
        return self._pending_reason
