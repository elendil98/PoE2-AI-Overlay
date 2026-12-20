"""poe.ninja PoE 2 profile sync client (refresh-character POST + model/9 GET) & auto-sync scheduler."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from typing import Any, Optional
from urllib.parse import quote, unquote, urlparse

import httpx

from poe2_overlay import __version__
from poe2_overlay.core.models import CharacterSummary, PassiveTreeSummary
from poe2_overlay.sync.pob_importer import BuildImportResult, import_from_pob_input

logger = logging.getLogger("poe2_overlay.poeninja")

_PROFILE_URL_RE = re.compile(
    r"/poe2/profile/([^/]+)/([^/]+)/character/([^/?#]+)",
    re.IGNORECASE,
)


def is_poeninja_url(text: str) -> bool:
    return "poe.ninja/" in text.strip().lower()


def parse_poeninja_profile_url(url: str) -> tuple[str, str, str]:
    """Parse (account, league, character) from a poe.ninja PoE 2 profile URL."""
    parsed = urlparse(url.strip())
    match = _PROFILE_URL_RE.search(parsed.path)
    if not match:
        raise ValueError(
            "Invalid poe.ninja PoE 2 URL. Expected: "
            "https://poe.ninja/poe2/profile/<account>/<league>/character/<char>"
        )
    return unquote(match.group(1)), unquote(match.group(2)), unquote(match.group(3))


def extract_poeninja_character_name(url: str) -> str:
    """Extract character name from a poe.ninja profile URL (handles trailing slashes & query params)."""
    cleaned = url.strip().rstrip("/")
    if not cleaned:
        return ""
    try:
        _acc, _league, char = parse_poeninja_profile_url(cleaned)
        return char.strip()
    except ValueError:
        parsed = urlparse(cleaned)
        parts = [unquote(p) for p in parsed.path.split("/") if p]
        for idx, seg in enumerate(parts):
            if seg.lower() == "character" and idx + 1 < len(parts):
                return parts[idx + 1].strip()
        return ""


def build_poeninja_endpoints(url: str) -> tuple[str, str]:
    """Build (POST refresh-character URL, GET model/9 URL) from a poe.ninja profile URL."""
    account, league, char = parse_poeninja_profile_url(url)
    enc_acc = quote(account, safe="-_.")
    enc_league = quote(league, safe="-_.")
    enc_char = quote(char, safe="-_.")
    refresh_url = f"https://poe.ninja/poe2/api/account/refresh-character/{enc_league}/{enc_char}"
    model_url = (
        f"https://poe.ninja/api/protected/characters/poe2/profile/characters/"
        f"{enc_acc}/{enc_league}/{enc_char}/model/9"
    )
    return refresh_url, model_url


class PoeninjaRefreshCooldown:
    """Tracks server-provided `waitSeconds` cooldown from POST refresh-character."""

    def __init__(self, *, default_wait_seconds: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        self.default_wait_seconds = max(1.0, float(default_wait_seconds))
        self._clock = clock
        self._next_refresh_allowed_at: float = 0.0

    def can_refresh(self) -> bool:
        return self._clock() >= self._next_refresh_allowed_at

    def record_wait(self, wait_seconds: Optional[float] = None) -> None:
        wait = self.default_wait_seconds if wait_seconds is None else max(0.0, float(wait_seconds))
        self._next_refresh_allowed_at = self._clock() + wait

    def remaining_seconds(self) -> float:
        return max(0.0, self._next_refresh_allowed_at - self._clock())


_DEFAULT_REFRESH_COOLDOWN = PoeninjaRefreshCooldown()


def _poeninja_headers(profile_url: str) -> dict[str, str]:
    return {
        "Accept": "application/json",
        "Referer": profile_url.strip(),
        "Origin": "https://poe.ninja",
        "User-Agent": (
            f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            f"PoE2-AI-Overlay/{__version__}"
        ),
    }


def parse_poeninja_char_model(payload: dict[str, Any], source_url: str = "") -> BuildImportResult:
    """Parse a poe.ninja `model/9` JSON response into a BuildImportResult."""
    char_model = payload.get("charModel")
    if not isinstance(char_model, dict):
        raise RuntimeError("Unexpected poe.ninja response: missing 'charModel' object.")

    raw_passives = char_model.get("passiveSelection") or []
    passive_ids: list[int] = []
    for nid in raw_passives:
        try:
            val = int(nid)
            if val > 0:
                passive_ids.append(val)
        except (TypeError, ValueError):
            continue

    pob_export = str(char_model.get("pathOfBuildingExport") or "").strip()
    if pob_export:
        result = import_from_pob_input(pob_export)
        if passive_ids and len(passive_ids) >= len(result.character.passive_tree.node_ids):
            result.character.passive_tree.node_ids = passive_ids
            result.character.passive_tree.node_count = len(passive_ids)
        result.character.source = "poeninja"
        result.character.source_ref = source_url.strip()
        return result

    char_name = str(char_model.get("name") or extract_poeninja_character_name(source_url) or "Unknown")
    char_class = str(char_model.get("class") or "")
    level = int(char_model.get("level") or 1)
    character = CharacterSummary(
        name=char_name,
        char_class=char_class,
        ascendancy=char_class,
        level=level,
        source="poeninja",
        source_ref=source_url.strip(),
        passive_tree=PassiveTreeSummary(
            node_ids=passive_ids,
            node_count=len(passive_ids),
        ),
    )
    return BuildImportResult(character=character, equipped_items={})


def import_from_poeninja(
    url: str,
    *,
    refresh_first: bool = True,
    timeout: float = 12.0,
    http_client: Optional[httpx.Client] = None,
    cooldown: Optional[PoeninjaRefreshCooldown] = None,
) -> BuildImportResult:
    """Refresh (respecting `waitSeconds`) and fetch `model/9` snapshot from poe.ninja."""
    refresh_url, model_url = build_poeninja_endpoints(url)
    headers = _poeninja_headers(url)
    cd = cooldown if cooldown is not None else _DEFAULT_REFRESH_COOLDOWN

    own_client = http_client is None
    client = http_client or httpx.Client(follow_redirects=True)
    try:
        if refresh_first and cd.can_refresh():
            r_post = client.post(refresh_url, headers=headers, timeout=timeout)
            if r_post.status_code in (403, 429):
                raise RuntimeError(
                    f"poe.ninja refresh blocked (HTTP {r_post.status_code}) — use Paste PoB Code."
                )
            if r_post.is_success:
                try:
                    post_json = r_post.json()
                    wait_s = float(post_json.get("waitSeconds", 60))
                except Exception:
                    wait_s = 60.0
                cd.record_wait(wait_s)
            else:
                cd.record_wait(60.0)
                logger.warning("poe.ninja refresh returned HTTP %d", r_post.status_code)

        r_get = client.get(model_url, headers=headers, timeout=timeout)
        if r_get.status_code in (403, 429):
            raise RuntimeError(
                f"poe.ninja snapshot blocked (HTTP {r_get.status_code}) — use Paste PoB Code."
            )
        r_get.raise_for_status()
        payload = r_get.json()
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected poe.ninja model/9 payload (expected JSON object).")
        return parse_poeninja_char_model(payload, source_url=url)
    finally:
        if own_client:
            client.close()


class PoeninjaAutoSyncScheduler:
    """Pure cooldown/interval scheduler for periodic and level-up poe.ninja sync attempts."""

    def __init__(
        self,
        *,
        interval_minutes: int = 10,
        level_up_cooldown_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.interval_seconds = max(300.0, float(interval_minutes) * 60.0)
        self.level_up_cooldown_seconds = max(0.0, float(level_up_cooldown_seconds))
        self._clock = clock
        self._last_attempt_at: Optional[float] = None

    def set_interval_minutes(self, interval_minutes: int) -> None:
        self.interval_seconds = max(300.0, float(interval_minutes) * 60.0)

    def can_run_periodic(self) -> bool:
        if self._last_attempt_at is None:
            return True
        return (self._clock() - self._last_attempt_at) >= self.interval_seconds

    def can_run_level_up(self) -> bool:
        if self._last_attempt_at is None:
            return True
        return (self._clock() - self._last_attempt_at) >= self.level_up_cooldown_seconds

    def mark_attempt(self) -> None:
        self._last_attempt_at = self._clock()
