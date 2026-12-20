"""Public GGG Character Window API client with >=30s rate-limit, 429/offline fallback & disk snapshot cache."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
from pydantic import BaseModel, Field

from poe2_overlay import __version__
from poe2_overlay.config import DATA_DIR
from poe2_overlay.core.io_utils import atomic_write_text

logger = logging.getLogger("poe2_overlay.ggg_client")

CHARACTER_SNAPSHOT_PATH = DATA_DIR / "character_snapshot.json"
GGG_GET_ITEMS_URL = "https://www.pathofexile.com/character-window/get-items"
GGG_GET_PASSIVES_URL = "https://www.pathofexile.com/character-window/get-passive-skills"
MIN_FETCH_INTERVAL_SECONDS = 30.0


class GGGClientError(RuntimeError):
    """Raised when the GGG public API fails and no cached snapshot is available."""


class CharacterSnapshot(BaseModel):
    account_name: str
    character_name: str
    realm: str = "poe2"
    fetched_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    level: int = 1
    char_class: str = ""
    ascendancy: str = ""
    league: str = ""
    equipped_items: list[dict[str, Any]] = Field(default_factory=list)
    jewels: list[dict[str, Any]] = Field(default_factory=list)
    passive_hashes: list[int] = Field(default_factory=list)
    mastery_effects: dict[str, int] = Field(default_factory=dict)


def load_character_snapshot(
    path: Path = CHARACTER_SNAPSHOT_PATH,
) -> Optional[CharacterSnapshot]:
    """Load the persisted CharacterSnapshot from disk if available and valid."""
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return CharacterSnapshot.model_validate(raw)
    except Exception as exc:
        logger.warning("Failed to load character snapshot %s: %s", path, exc)
        return None


def save_character_snapshot(
    snapshot: CharacterSnapshot,
    path: Path = CHARACTER_SNAPSHOT_PATH,
) -> None:
    """Persist CharacterSnapshot atomically to data/character_snapshot.json."""
    atomic_write_text(path, snapshot.model_dump_json(indent=2))


class GGGPublicClient:
    """Rate-limited client for Path of Exile public character-window endpoints."""

    def __init__(
        self,
        *,
        snapshot_path: Path = CHARACTER_SNAPSHOT_PATH,
        min_interval_seconds: float = MIN_FETCH_INTERVAL_SECONDS,
        timeout_seconds: float = 12.0,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self.snapshot_path = snapshot_path
        self.min_interval_seconds = max(MIN_FETCH_INTERVAL_SECONDS, float(min_interval_seconds))
        self.timeout_seconds = timeout_seconds
        self._http_client = http_client
        self._last_fetch_mono: float = 0.0
        self._retry_after_mono: float = 0.0

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": f"PoE2-AI-Overlay/{__version__} (public character-window reader)",
            "Accept": "application/json",
        }

    def _request_json(
        self,
        client: httpx.Client,
        url: str,
        params: dict[str, str],
    ) -> dict[str, Any]:
        resp = client.get(url, params=params, headers=self._headers(), timeout=self.timeout_seconds)
        if resp.status_code == 429:
            retry_hdr = resp.headers.get("Retry-After", "60")
            try:
                wait_s = max(30.0, float(retry_hdr))
            except ValueError:
                wait_s = 60.0
            self._retry_after_mono = time.monotonic() + wait_s
            raise GGGClientError(f"429 Too Many Requests (Retry-After {wait_s:.0f}s)")
        if resp.status_code == 403:
            raise GGGClientError(
                "403 Forbidden — GGG character-window endpoint requires OAuth2 on PoE 2; use Sync from Path of Building 2 / poe.ninja."
            )
        if resp.status_code == 404:
            raise GGGClientError("404 Not Found — account or character name not found")
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            raise GGGClientError(f"Unexpected JSON payload from {url}")
        return data

    def fetch_character_snapshot(
        self,
        account_name: str,
        character_name: str,
        *,
        realm: str = "poe2",
        force: bool = False,
    ) -> tuple[CharacterSnapshot, bool]:
        """Fetch public character items + passive skills with >=30s rate limit and offline cache fallback.

        Returns (CharacterSnapshot, from_cache).
        """
        acc = account_name.strip()
        char = character_name.strip()
        if not acc or not char:
            raise ValueError("Both account_name and character_name are required.")

        now = time.monotonic()
        cached = load_character_snapshot(self.snapshot_path)
        same_target = (
            cached is not None
            and cached.account_name.lower() == acc.lower()
            and cached.character_name.lower() == char.lower()
        )

        # Respect >=30s internal rate limit and any active 429 Retry-After window
        if same_target and cached is not None:
            if now < self._retry_after_mono:
                logger.info("GGG API in 429 cooldown — returning cached snapshot")
                return cached, True
            if not force and self._last_fetch_mono > 0 and (now - self._last_fetch_mono) < self.min_interval_seconds:
                logger.info("GGG API rate-limit (<%.0fs) — returning cached snapshot", self.min_interval_seconds)
                return cached, True

        params = {
            "accountName": acc,
            "character": char,
            "realm": realm,
        }

        own_client = self._http_client is None
        client = self._http_client or httpx.Client(follow_redirects=True)
        try:
            items_payload = self._request_json(client, GGG_GET_ITEMS_URL, params)
            passives_payload = self._request_json(client, GGG_GET_PASSIVES_URL, params)
            self._last_fetch_mono = time.monotonic()
        except Exception as exc:
            logger.warning("GGG API fetch failed (%s: %s)", type(exc).__name__, exc)
            if same_target and cached is not None:
                logger.info("Falling back to cached character snapshot (%s)", cached.fetched_at)
                return cached, True
            raise GGGClientError(str(exc)) from exc
        finally:
            if own_client:
                client.close()

        char_info = items_payload.get("character") or {}
        raw_items = items_payload.get("items") or []
        equipped = [
            it for it in raw_items
            if isinstance(it, dict) and str(it.get("inventoryId", "")).lower() != "maininventory"
        ]

        raw_jewels = passives_payload.get("items") or []
        jewels = [j for j in raw_jewels if isinstance(j, dict)]

        raw_hashes = passives_payload.get("hashes") or []
        hashes: list[int] = []
        for h in raw_hashes:
            try:
                hashes.append(int(h))
            except (TypeError, ValueError):
                continue

        masteries_raw = passives_payload.get("mastery_effects") or {}
        masteries: dict[str, int] = {}
        if isinstance(masteries_raw, dict):
            for k, v in masteries_raw.items():
                try:
                    masteries[str(k)] = int(v)
                except (TypeError, ValueError):
                    continue

        snapshot = CharacterSnapshot(
            account_name=acc,
            character_name=str(char_info.get("name") or char),
            realm=realm,
            level=int(char_info.get("level") or 1),
            char_class=str(char_info.get("class") or ""),
            ascendancy=str(char_info.get("ascendancyClass") or char_info.get("class") or ""),
            league=str(char_info.get("league") or ""),
            equipped_items=equipped,
            jewels=jewels,
            passive_hashes=hashes,
            mastery_effects=masteries,
        )
        save_character_snapshot(snapshot, self.snapshot_path)
        logger.info(
            "Synced GGG snapshot for %s (Lvl %d, %d items, %d jewels, %d passive hashes)",
            snapshot.character_name,
            snapshot.level,
            len(snapshot.equipped_items),
            len(snapshot.jewels),
            len(snapshot.passive_hashes),
        )
        return snapshot, False
