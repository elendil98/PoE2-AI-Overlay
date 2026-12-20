"""Unit tests for Client.txt event parsing, AutoSyncTrigger debounce/cooldown, and log rotation."""

from __future__ import annotations

from pathlib import Path

from poe2_overlay.config import AppConfig
from poe2_overlay.sync.log_watcher import AutoSyncTrigger, ClientLogWatcher, parse_log_chunk


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.t = start

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


def test_parse_log_chunk_level_up_and_zone_change() -> None:
    sample = "\n".join(
        [
            '2026/12/19 20:01:02 123456 cff94558 [INFO Client 1234] Generating level 65 area "G1_town"',
            "2026/12/19 20:01:04 123457 cff94558 [INFO Client 1234] : You have entered Clearfell Encampment.",
            "2026/12/19 20:05:11 123458 cff94558 [INFO Client 1234] : TestHero (Titan) is now level 55",
            "2026/12/19 20:06:00 123459 cff94558 [INFO Client 1234] : TestHero has been slain.",
        ]
    )
    events = parse_log_chunk(sample)
    assert events == [
        ("area_level", 65, "G1_town"),
        ("area", "Clearfell Encampment"),
        ("level", "TestHero", "Titan", 55),
        ("death", "TestHero"),
    ]


def test_auto_sync_trigger_level_up_debounce_and_character_filter() -> None:
    clock = _FakeClock(start=100.0)
    trigger = AutoSyncTrigger(
        level_up_debounce_seconds=18.0,
        zone_change_cooldown_seconds=75.0,
        min_sync_interval_seconds=30.0,
        active_character_name="TestHero",
        clock=clock,
    )

    # Another character's level-up is ignored
    assert trigger.on_level_up("Mallrn") is False
    assert trigger.poll_due() is None

    # Active character level-up schedules after 18s debounce
    assert trigger.on_level_up("testhero") is True
    assert trigger.pending_reason == "level_up"
    clock.advance(10.0)
    assert trigger.poll_due() is None

    # Reaching debounce fires the trigger
    clock.advance(8.0)
    assert trigger.poll_due() == "level_up"
    assert trigger.poll_due() is None

    # Completing sync records timestamp; immediate level-up respects >= 30s rate limit
    trigger.mark_sync_completed(success=True)
    assert trigger.on_level_up("TestHero") is True
    clock.advance(18.0)
    assert trigger.poll_due() is None
    clock.advance(12.0)
    assert trigger.poll_due() == "level_up"


def test_auto_sync_trigger_zone_change_cooldown() -> None:
    clock = _FakeClock(start=500.0)
    trigger = AutoSyncTrigger(
        level_up_debounce_seconds=18.0,
        zone_change_cooldown_seconds=75.0,
        min_sync_interval_seconds=30.0,
        clock=clock,
    )

    # First zone change (never synced yet) triggers immediately
    assert trigger.on_zone_change() is True
    assert trigger.poll_due() == "zone_change"
    trigger.mark_sync_completed(success=True)

    # Zone change within 75s cooldown is ignored
    clock.advance(45.0)
    assert trigger.on_zone_change() is False
    assert trigger.poll_due() is None

    # Zone change after 75s cooldown triggers
    clock.advance(31.0)
    assert trigger.on_zone_change() is True
    assert trigger.poll_due() == "zone_change"


def test_client_log_watcher_handles_truncation_and_missing_file(tmp_path: Path) -> None:
    log_file = tmp_path / "Client.txt"
    log_file.write_text(
        "2026/12/19 20:00:00 [INFO Client 1] : You have entered The Hunting Grounds.\n",
        encoding="utf-8",
    )
    watcher = ClientLogWatcher()
    watcher.state.log_path = log_file
    watcher._initial_scan(log_file)
    assert watcher.state.current_zone == "The Hunting Grounds"

    seen_zones: list[str] = []
    watcher.zone_changed.connect(lambda zone, _lvl: seen_zones.append(zone))

    # Simulate log truncation/rotation with a shorter file
    log_file.write_text(
        "2026/12/19 20:10:00 [INFO Client 1] : You have entered Ogham Manor.\n",
        encoding="utf-8",
    )
    watcher._poll()
    assert watcher.state.current_zone == "Ogham Manor"
    assert seen_zones == ["Ogham Manor"]

    # Missing file never raises
    log_file.unlink()
    watcher._poll()


def test_app_config_ggg_sync_fields_persist(tmp_path: Path) -> None:
    cfg_path = tmp_path / "config.json"
    cfg = AppConfig(
        ggg_account_name="Exile#1234",
        ggg_character_name="TestHero",
        ggg_auto_sync=True,
    )
    cfg.save(cfg_path)
    loaded = AppConfig.load(cfg_path)
    assert loaded.ggg_account_name == "Exile#1234"
    assert loaded.ggg_character_name == "TestHero"
    assert loaded.ggg_auto_sync is True
