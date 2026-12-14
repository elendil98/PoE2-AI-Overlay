"""poe.ninja URL helper explaining official PoB2 export workflow."""

from __future__ import annotations

from poe2_overlay.sync.pob_importer import BuildImportResult


def is_poeninja_url(text: str) -> bool:
    return "poe.ninja/" in text.strip().lower()


def import_from_poeninja(url: str, timeout: float = 12.0) -> BuildImportResult:
    """poe.ninja blocks direct automated requests (403) on profile/character pages."""
    raise RuntimeError(
        "poe.ninja blocks direct automated requests on character/profile pages (HTTP 403). "
        "Open your character page in the browser, click 'Copy PoB code', and paste the code here "
        "(or press F5 → F6 on your equipped items directly in-game)."
    )
