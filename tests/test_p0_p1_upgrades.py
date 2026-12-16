"""Unit tests for P0 + P1 Exile Advisor inspired upgrades."""

from __future__ import annotations

from pathlib import Path

from poe2_overlay.core.item_parser import parse_poe2_item, sanitize_poe2_line
from poe2_overlay.core.local_rules import evaluate_locally, extract_flask_charm_metrics
from poe2_overlay.core.models import Verdict
from poe2_overlay.core.stat_extractor import extract_item_stats, to_mod_signature
from poe2_overlay.sync.gear_manager import GearManager
from poe2_overlay.sync.log_watcher import parse_log_chunk
from poe2_overlay.sync.profile_builder import create_sample_stormlord_import
from poe2_overlay.sync.vendor_search import PRESET_LABELS, SEARCH_LIMIT, generate_vendor_search


def _make_gm(tmp_path: Path) -> GearManager:
    gm = GearManager(profiles_dir=tmp_path / "profiles", active_profile="test")
    gm.import_build(create_sample_stormlord_import())
    return gm


def test_p0_normalized_extra_stats_and_unknown_mods():
    item = parse_poe2_item(
        """Item Class: Amulets
Rarity: Rare
Storm Heart
Solar Amulet
--------
Item Level: 75
--------
+15 to Spirit (implicit)
--------
8% increased maximum Life
10% increased Skill Speed
+2% to all maximum Resistances
Gain 12% of Physical Damage as Extra Lightning Damage
14% of Damage taken Recouped as Life
You gain Onslaught for 4 seconds on Kill
"""
    )
    assert item is not None
    st = extract_item_stats(item)
    assert st.extra_stats["life_pct"] == 8.0
    assert st.extra_stats["skill_speed"] == 10.0
    assert st.extra_stats["max_res"] == 6.0  # +2% all max res -> x3
    assert st.extra_stats["extra_gain"] == 12.0
    assert st.extra_stats["life_recoup"] == 14.0
    assert any("Onslaught" in u for u in st.unknown_mods)


def test_p0_deterministic_flask_and_charm_comparator_zero_tokens(tmp_path):
    gm = _make_gm(tmp_path)

    old_flask = parse_poe2_item(
        """Item Class: Life Flasks
Rarity: Magic
Medium Life Flask
--------
Recovers 150 Life over 3 Seconds
Consumes 10 of 50 Charges on use
--------
Item Level: 35
"""
    )
    new_flask = parse_poe2_item(
        """Item Class: Life Flasks
Rarity: Magic
Gargantuan Life Flask of the Brewer
--------
Recovers 320 Life over 2.5 Seconds
Consumes 10 of 70 Charges on use
--------
Item Level: 52
--------
25% increased Charges gained
20% of Recovery applied Instantly
"""
    )
    assert old_flask is not None and new_flask is not None
    gm.equip_item(old_flask, slot_override="Life Flask")

    m_new = extract_flask_charm_metrics(new_flask)
    assert m_new["recover"] == 320.0
    assert m_new["uses"] == 7.0
    assert m_new["instant"] == 20.0

    dec = evaluate_locally(new_flask, gm.profile, gm.gear)
    assert dec.needs_ai is False
    assert dec.result.verdict == Verdict.EQUIP
    assert dec.result.tokens_used == 0

    # Charm with same base -> deterministic 0-token comparison
    c1 = parse_poe2_item(
        "Item Class: Charms\nRarity: Magic\nRuby Charm\n--------\nLasts 3 Seconds\nConsumes 40 of 40 Charges on use\n--------\nItem Level: 30"
    )
    c2 = parse_poe2_item(
        "Item Class: Charms\nRarity: Magic\nRuby Charm of the Constant\n--------\nLasts 4 Seconds\nConsumes 20 of 40 Charges on use\n--------\nItem Level: 48\n--------\n25% increased Charges gained"
    )
    assert c1 is not None and c2 is not None
    gm.equip_item(c1, slot_override="Charm 1")
    gm.equip_item(
        parse_poe2_item("Item Class: Charms\nRarity: Magic\nTopaz Charm\n--------\nItem Level: 30"),
        slot_override="Charm 2",
    )
    gm.equip_item(
        parse_poe2_item("Item Class: Charms\nRarity: Magic\nStaunching Charm\n--------\nItem Level: 30"),
        slot_override="Charm 3",
    )
    dec_c = evaluate_locally(c2, gm.profile, gm.gear)
    assert dec_c.needs_ai is False
    assert dec_c.result.verdict == Verdict.EQUIP

    # Augmented Mana Flask (with "(augmented)" and European comma decimal "2,30") vs weaker Normal flask
    eq_mana = parse_poe2_item(
        "Item Class: Mana Flasks\nRarity: Magic\nHearty Transcendent Mana Flask of the Doctor\n--------\nRecovers 285 (augmented) Mana over 2,30 (augmented) Seconds\nConsumes 10 of 75 Charges on use\n--------\nItem Level: 52"
    )
    white_mana = parse_poe2_item(
        "Item Class: Mana Flasks\nRarity: Normal\nGargantuan Mana Flask\n--------\nRecovers 185 Mana over 2 Seconds\nConsumes 10 of 75 Charges on use\n--------\nItem Level: 49"
    )
    assert eq_mana is not None and white_mana is not None
    gm.equip_item(eq_mana, slot_override="Mana Flask")
    dec_m = evaluate_locally(white_mana, gm.profile, gm.gear)
    assert dec_m.needs_ai is False
    assert dec_m.result.verdict == Verdict.SELL
    assert "DOWNGRADE" in (dec_m.result.comparison_badge or "")


def test_p0_rune_potential_projection_rescues_near_upgrade_armour(tmp_path):
    gm = _make_gm(tmp_path)
    # Equip solid boots first
    eq_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Grim Spark
Stacked Sabatons
--------
Armour: 140
--------
Item Level: 50
--------
+60 to maximum Life
20% increased Movement Speed
+22% to Cold Resistance
"""
    )
    assert eq_boots is not None
    gm.equip_item(eq_boots, slot_override="Boots")

    # Candidate slightly weaker on paper, BUT has 2 empty sockets!
    cand_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Iron Step
Stacked Sabatons
--------
Armour: 145
Sockets: S S
--------
Item Level: 52
--------
+55 to maximum Life
20% increased Movement Speed
+10% to Cold Resistance
"""
    )
    assert cand_boots is not None
    dec = evaluate_locally(cand_boots, gm.profile, gm.gear)
    assert dec.result.verdict == Verdict.SIDEGRADE
    assert dec.result.potential_note is not None
    assert "Rune" in dec.result.potential_note


def test_p1_vendor_regex_generator_all_presets_within_50_chars(tmp_path):
    gm = _make_gm(tmp_path)
    for preset_key, _label in PRESET_LABELS:
        regex = generate_vendor_search(gm.profile, gm.gear, preset=preset_key)
        assert regex.startswith('"') and regex.endswith('"')
        assert 4 <= len(regex) <= SEARCH_LIMIT, f"{preset_key} exceeded 50 chars: {regex}"


def test_p1_client_log_parser_extracts_zone_level_and_deaths():
    sample_log = """
2026/12/14 18:10:01 12345 [INFO Client 1234] Generating level 52 area "G3_1" with seed 999
2026/12/14 18:10:02 12346 [INFO Client 1234] : You have entered Kingsmarch.
2026/12/14 18:12:44 12399 [INFO Client 1234] : Dervorin (Master at Arms) is now level 51
2026/12/14 18:14:10 12450 [INFO Client 1234] : Dervorin has been slain.
"""
    events = parse_log_chunk(sample_log)
    assert ("area_level", 52, "G3_1") in events
    assert ("area", "Kingsmarch") in events
    assert ("level", "Dervorin", "Master at Arms", 51) in events
    assert ("death", "Dervorin") in events


def test_sanitizer_o1_signature_and_never_silent_zero_guardrail(tmp_path):
    # 1. Single sanitizer strips (augmented), (unmet), roll ranges, and EU decimal commas
    raw = "Recovers 285(260-300) (augmented) Mana over 2,30 (augmented) Seconds"
    assert sanitize_poe2_line(raw) == "Recovers 285 Mana over 2.30 Seconds"

    # 2. O(1) signature lookup normalizes +/no-+ and tags to identical canonical key
    s1, v1 = to_mod_signature("+32(30-35)% of Armour also applies to Elemental Damage")
    s2, v2 = to_mod_signature("32% of Armour also applies to Elemental Damage (augmented)")
    assert s1 == s2 == "#% of armour also applies to elemental damage"
    assert v1 == v2 == [32.0]

    # 3. Never Silent Zero guardrail: equipped Rare with unscored league mods must NOT be auto-replaced!
    gm = _make_gm(tmp_path)
    eq_special = parse_poe2_item(
        """Item Class: Belts
Rarity: Rare
Mystery Sash
Heavy Belt
--------
Item Level: 55
--------
Enemies in your Presence are Intimidated
Trigger Level 15 Nova on Dodge Roll
"""
    )
    cand_belt = parse_poe2_item(
        """Item Class: Belts
Rarity: Rare
Plain Belt
Heavy Belt
--------
Item Level: 50
--------
+40 to maximum Life
+15% to Fire Resistance
"""
    )
    assert eq_special is not None and cand_belt is not None
    gm.equip_item(eq_special, slot_override="Belt")
    dec = evaluate_locally(cand_belt, gm.profile, gm.gear)
    assert dec.needs_ai is True
    assert dec.result.verdict == Verdict.SIDEGRADE


def test_atomic_io_backup_and_sqlite_cache_wal_lru(tmp_path):
    from poe2_overlay.core.cache import EvalCache
    from poe2_overlay.core.io_utils import atomic_write_text, backup_corrupt_file
    from poe2_overlay.core.models import EvalResult

    # 1. Atomic write & corrupt backup
    cfg_file = tmp_path / "config.json"
    atomic_write_text(cfg_file, '{"ok": true}')
    assert cfg_file.read_text(encoding="utf-8") == '{"ok": true}'
    assert not cfg_file.with_suffix(".json.tmp").exists()

    backup_corrupt_file(cfg_file, "test corruption")
    assert cfg_file.with_suffix(".json.corrupt.bak").exists()

    # 2. SQLite WAL mode, connection closing, potential_note persistence, and LRU eviction cap
    import contextlib
    import sqlite3

    db_path = tmp_path / "wal_cache.db"
    cache = EvalCache(db_path=db_path, max_entries=50)
    with contextlib.closing(sqlite3.connect(db_path)) as conn:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    assert str(journal_mode).lower() == "wal"

    for i in range(60):
        cache.put(
            item_hash=f"h{i}",
            profile_hash="p1",
            item_title=f"Item {i}",
            item_class="Rings",
            result=EvalResult(
                verdict=Verdict.SIDEGRADE,
                summary=f"Summary {i}",
                potential_note=f"With Rune {i}" if i == 59 else None,
                source="local",
            ),
        )
    recent = cache.get_recent(limit=100)
    assert len(recent) == 50  # Evicted oldest 10
    hit = cache.get("h59", "p1")
    assert hit is not None
    assert hit.potential_note == "With Rune 59"

    # On Windows, unlinking the DB immediately proves no lingering unclosed SQLite handles
    db_path.unlink()
    assert not db_path.exists()
