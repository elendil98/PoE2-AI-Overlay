"""Unit tests for dual vs_equip_pct / vs_build_pct scoring and Build Target fit reasons."""

from __future__ import annotations

from poe2_overlay.ai.prompts import SYSTEM_PROMPT
from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.local_rules import RULES_VERSION, evaluate_locally
from poe2_overlay.core.models import (
    BuildBlueprint,
    BuildProfile,
    CharacterSummary,
    EquippedGearState,
    EquippedSlotItem,
)
from poe2_overlay.core.stat_extractor import extract_item_stats


def _parse_required(raw: str):
    item = parse_poe2_item(raw)
    assert item is not None
    return item


def test_vs_equip_and_vs_build_diverge_on_gap_filling_slot_goal_item() -> None:
    """Candidate loses minor Life & capped Fire Res, yet fills uncapped Cold Res gap & slot goal."""
    assert RULES_VERSION == "v11"

    equipped_raw = """Item Class: Belts
Rarity: Rare
Doom Tether
Heavy Belt
--------
Item Level: 52
--------
+80 to maximum Life
+35% to Fire Resistance
+25 to Strength
"""
    candidate_raw = """Item Class: Belts
Rarity: Rare
Frost Ward
Heavy Belt
--------
Item Level: 52
--------
+55 to maximum Life
+38% to Cold Resistance
"""
    eq_item = _parse_required(equipped_raw)
    cand_item = _parse_required(candidate_raw)

    profile = BuildProfile(
        character=CharacterSummary(name="TestHero", level=54, char_class="Warrior"),
        res_totals={"fire": 80, "cold": 25, "lightning": 75, "chaos": 0},
        res_caps={"fire": 75, "cold": 75, "lightning": 75, "chaos": 75},
        res_gaps={"fire": 5, "cold": -50, "lightning": 0, "chaos": -75},
        attr_margins={"str": 40, "dex": 25, "int": 25},
        stat_weights={"life": 1.0, "fire_res": 0.9, "cold_res": 0.9, "lightning_res": 0.9, "chaos_res": 0.4},
    )
    blueprint = BuildBlueprint(
        mode="flexible",
        summary="Cold-res gap closing build.",
        slot_targets={"Belt": ["Maximum Life", "Cold Resistance"]},
    )
    gear = EquippedGearState(
        slots={
            "Belt": EquippedSlotItem(
                slot="Belt",
                item=eq_item,
                stats=extract_item_stats(eq_item),
                slot_score=60.0,
            )
        }
    )

    dec = evaluate_locally(cand_item, profile, gear, blueprint=blueprint)
    assert dec.result.vs_equip_pct is not None
    assert dec.result.vs_build_pct is not None
    # Against target build (uncapped Cold Res gap + slot goal), candidate strongly beats direct swap delta
    assert dec.result.vs_build_pct > dec.result.vs_equip_pct
    assert dec.result.vs_build_pct > 0
    assert any("Cold Res" in r for r in dec.result.build_fit_reasons)
    assert any("Goal:" in r for r in dec.result.build_fit_reasons)


def test_build_fit_reasons_reflect_iron_reflexes_and_prompt_separates_criteria() -> None:
    eq_raw = """Item Class: Body Armours
Rarity: Rare
Rust Shell
Plate Vest
--------
Armour: 200
--------
Item Level: 50
--------
+30 to maximum Life
"""
    cand_raw = """Item Class: Body Armours
Rarity: Rare
Wind Guard
Quilted Vest
--------
Evasion Rating: 420
--------
Item Level: 50
--------
+70 to maximum Life
+25% to Lightning Resistance
"""
    eq_item = _parse_required(eq_raw)
    cand_item = _parse_required(cand_raw)

    profile = BuildProfile(
        character=CharacterSummary(name="TestHero", level=54, char_class="Warrior"),
        active_keystones=["Iron Reflexes"],
        res_totals={"fire": 75, "cold": 75, "lightning": 30, "chaos": 0},
        res_caps={"fire": 75, "cold": 75, "lightning": 75, "chaos": 75},
        res_gaps={"fire": 0, "cold": 0, "lightning": -45, "chaos": -75},
        stat_weights={"life": 1.0, "armour": 1.0, "evasion": 0.1, "lightning_res": 0.8},
    )
    gear = EquippedGearState(
        slots={
            "Body Armour": EquippedSlotItem(
                slot="Body Armour",
                item=eq_item,
                stats=extract_item_stats(eq_item),
                slot_score=30.0,
            )
        }
    )

    dec = evaluate_locally(cand_item, profile, gear)
    assert dec.result.vs_build_pct is not None and dec.result.vs_build_pct > 0
    assert any("Iron Reflexes" in r for r in dec.result.build_fit_reasons)
    assert "Target Build" in SYSTEM_PROMPT
    assert "market value" in SYSTEM_PROMPT
