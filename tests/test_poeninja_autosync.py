"""Unit tests for poe.ninja auto-sync scheduler, URL parsing, config persistence & Sync Now."""

from __future__ import annotations

import base64
import zlib
from pathlib import Path

import httpx
import pytest

from poe2_overlay.config import AppConfig
from poe2_overlay.sync.poeninja_client import (
    PoeninjaAutoSyncScheduler,
    PoeninjaRefreshCooldown,
    build_poeninja_endpoints,
    extract_poeninja_character_name,
    import_from_poeninja,
    parse_poeninja_char_model,
)


class _FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def test_poeninja_character_name_extraction_and_config_defaults(tmp_path: Path) -> None:
    url = "https://poe.ninja/poe2/profile/TestAccount-0001/standard/character/TestHero"
    assert extract_poeninja_character_name(url) == "TestHero"
    assert extract_poeninja_character_name(url + "/") == "TestHero"
    assert extract_poeninja_character_name("https://poe.ninja/poe2/builds") == ""

    cfg_path = tmp_path / "config.json"
    cfg = AppConfig(
        poeninja_profile_url=url,
        poeninja_auto_sync=True,
        poeninja_sync_interval_minutes=10,
    )
    cfg.save(cfg_path)
    loaded = AppConfig.load(cfg_path)
    assert loaded.poeninja_profile_url == url
    assert loaded.poeninja_auto_sync is True
    assert loaded.poeninja_sync_interval_minutes == 10


def test_poeninja_autosync_scheduler_periodic_and_level_up_cooldowns() -> None:
    clock = _FakeClock(start=100.0)
    # Even if interval_minutes < 5 is passed, enforces >= 300s (5 min)
    sched = PoeninjaAutoSyncScheduler(
        interval_minutes=2,
        level_up_cooldown_seconds=60.0,
        clock=clock,
    )
    assert sched.interval_seconds == 300.0
    assert sched.can_run_periodic() is True
    assert sched.can_run_level_up() is True

    sched.mark_attempt()
    # Immediately after attempt, neither periodic nor level-up may run
    assert sched.can_run_periodic() is False
    assert sched.can_run_level_up() is False

    # After 60s, level-up is allowed again, periodic still blocked
    clock.advance(60.0)
    assert sched.can_run_level_up() is True
    assert sched.can_run_periodic() is False

    # After full 300s (5 min), periodic is allowed again
    clock.advance(240.0)
    assert sched.can_run_periodic() is True

    # Updating interval to 10 min extends required wait
    sched.mark_attempt()
    sched.set_interval_minutes(10)
    clock.advance(300.0)
    assert sched.can_run_periodic() is False
    clock.advance(300.0)
    assert sched.can_run_periodic() is True


def test_build_poeninja_endpoints_and_char_model_parsing() -> None:
    url = "https://poe.ninja/poe2/profile/TestAccount-0001/standard/character/TestHero"
    refresh_url, model_url = build_poeninja_endpoints(url)
    assert refresh_url == "https://poe.ninja/poe2/api/account/refresh-character/standard/TestHero"
    assert (
        model_url
        == "https://poe.ninja/api/protected/characters/poe2/profile/characters/TestAccount-0001/standard/TestHero/model/9"
    )

    # 1. Without pathOfBuildingExport -> parses passiveSelection directly
    payload_no_pob = {
        "type": "found",
        "charModel": {
            "name": "TestHero",
            "class": "Titan",
            "level": 58,
            "league": "standard",
            "passiveSelection": [28492, 116, 55],
            "keystones": [{"name": "Iron Reflexes"}],
            "defensiveStats": {"life": 1800, "armour": 4200, "evasion": 0},
        },
    }
    res_direct = parse_poeninja_char_model(payload_no_pob, source_url=url)
    assert res_direct.character.name == "TestHero"
    assert res_direct.character.level == 58
    assert res_direct.character.passive_tree.node_ids == [28492, 116, 55]
    assert res_direct.character.source == "poeninja"

    # 2. With pathOfBuildingExport -> delegates to PoB2 importer and keeps passiveSelection
    pob_xml = (
        '<PathOfBuilding2><Build level="61" className="Warrior" ascendClassName="Titan"/>'
        '<Tree><Spec nodes="28492"/></Tree><Items/></PathOfBuilding2>'
    )
    pob_code = base64.urlsafe_b64encode(zlib.compress(pob_xml.encode("utf-8"))).decode("ascii")
    payload_with_pob = {
        "type": "found",
        "charModel": {
            "name": "TestHero",
            "class": "Titan",
            "level": 61,
            "passiveSelection": [28492, 116],
            "pathOfBuildingExport": pob_code,
        },
    }
    res_pob = parse_poeninja_char_model(payload_with_pob, source_url=url)
    assert res_pob.character.level == 61
    assert res_pob.character.passive_tree.node_ids == [28492, 116]
    assert res_pob.character.source == "poeninja"


def test_import_from_poeninja_respects_wait_seconds_and_handles_403() -> None:
    url = "https://poe.ninja/poe2/profile/TestAccount-0001/standard/character/TestHero"
    clock = _FakeClock(start=100.0)
    cooldown = PoeninjaRefreshCooldown(default_wait_seconds=60.0, clock=clock)
    calls: list[tuple[str, str, str, str]] = []
    block_403 = False

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(
            (
                request.method,
                str(request.url),
                request.headers.get("referer", ""),
                request.headers.get("origin", ""),
            )
        )
        if block_403:
            return httpx.Response(403, text="Forbidden")
        if request.method == "POST":
            return httpx.Response(200, json={"success": True, "waitSeconds": 60, "buttonText": "Up-to-date"})
        return httpx.Response(
            200,
            json={
                "type": "found",
                "charModel": {
                    "name": "TestHero",
                    "class": "Titan",
                    "level": 59,
                    "passiveSelection": [28492, 116],
                },
            },
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(_handler))

    # First call: sends POST refresh-character + GET model/9 with Referer & Origin
    res1 = import_from_poeninja(url, refresh_first=True, http_client=mock_http, cooldown=cooldown)
    assert res1.character.level == 59
    assert [c[0] for c in calls] == ["POST", "GET"]
    assert calls[0][2] == url
    assert calls[0][3] == "https://poe.ninja"

    # Second call 20s later: within waitSeconds=60 -> skips POST, only runs GET
    clock.advance(20.0)
    res2 = import_from_poeninja(url, refresh_first=True, http_client=mock_http, cooldown=cooldown)
    assert res2.character.level == 59
    assert [c[0] for c in calls] == ["POST", "GET", "GET"]

    # After 40s more (total 60s): POST is allowed again
    clock.advance(40.0)
    import_from_poeninja(url, refresh_first=True, http_client=mock_http, cooldown=cooldown)
    assert [c[0] for c in calls] == ["POST", "GET", "GET", "POST", "GET"]

    # 403 Cloudflare/block raises clean RuntimeError without crashing
    block_403 = True
    with pytest.raises(RuntimeError, match="403"):
        import_from_poeninja(url, refresh_first=False, http_client=mock_http, cooldown=cooldown)
