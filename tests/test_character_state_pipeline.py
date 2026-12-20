"""Unit tests for the Character State Pipeline: ggg_client, passive_resolver, stat_aggregator & Iron Reflexes."""

from __future__ import annotations

import json

import httpx

from poe2_overlay.ai.prompts import JUDGE_SYSTEM_PROMPT, SYSTEM_PROMPT, build_compact_eval_payload
from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.local_rules import evaluate_locally, score_non_weapon_item
from poe2_overlay.core.models import (
    BuildProfile,
    CharacterSummary,
    EquippedGearState,
    EquippedSlotItem,
    Verdict,
)
from poe2_overlay.core.stat_extractor import extract_item_stats
from poe2_overlay.ggg_client import GGGPublicClient, load_character_snapshot
from poe2_overlay.passive_resolver import PassiveBonuses, resolve_passives
from poe2_overlay.stat_aggregator import compute_effective_stats, evaluate_what_if_swap


def test_ggg_public_client_fetch_rate_limit_and_429_fallback(tmp_path):
    """Verify GGGPublicClient fetches items+passives, caches to disk, enforces >=30s rate-limit, and handles 429."""
    http_calls = 0
    return_429 = False

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        if return_429:
            return httpx.Response(429, headers={"Retry-After": "45"}, json={"error": "rate limited"})
        if "get-items" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "character": {
                        "name": "TestHero",
                        "class": "Duelist",
                        "ascendancyClass": "Master at Arms",
                        "level": 58,
                        "league": "Standard",
                    },
                    "items": [
                        {"inventoryId": "BodyArmour", "name": "Blight Hide", "typeLine": "Scale Mail"},
                        {"inventoryId": "MainInventory", "name": "Looted Trash", "typeLine": "Iron Ring"},
                    ],
                },
            )
        if "get-passive-skills" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "hashes": [28492, 46565, 7275],
                    "items": [
                        {
                            "typeLine": "Ruby Jewel",
                            "explicitMods": [
                                "+12% to Fire Resistance",
                                "14% increased Armour and Evasion",
                            ],
                        }
                    ],
                    "mastery_effects": {"123": 456},
                },
            )
        return httpx.Response(404)

    mock_http = httpx.Client(transport=httpx.MockTransport(_handler))
    snap_path = tmp_path / "character_snapshot.json"
    client = GGGPublicClient(snapshot_path=snap_path, min_interval_seconds=30.0, http_client=mock_http)

    # 1. Initial live fetch hits both endpoints and persists snapshot (excluding MainInventory)
    snap, from_cache = client.fetch_character_snapshot("MyAccount", "TestHero")
    assert from_cache is False
    assert http_calls == 2
    assert snap.level == 58
    assert len(snap.equipped_items) == 1
    assert len(snap.jewels) == 1
    assert 28492 in snap.passive_hashes
    assert load_character_snapshot(snap_path) is not None

    # 2. Immediate second call hits >=30s rate limit and returns cached snapshot without HTTP
    snap2, from_cache2 = client.fetch_character_snapshot("MyAccount", "TestHero")
    assert from_cache2 is True
    assert http_calls == 2
    assert snap2.level == 58

    # 3. Forced call hitting 429 falls back gracefully to cached snapshot
    return_429 = True
    snap3, from_cache3 = client.fetch_character_snapshot("MyAccount", "TestHero", force=True)
    assert from_cache3 is True
    assert snap3.character_name == "TestHero"


def test_passive_resolver_extracts_keystones_tree_nodes_and_jewels(tmp_path):
    """Verify resolve_passives extracts Iron Reflexes from poe2_keystones.json + tree stats + Base Jewels."""
    tree_path = tmp_path / "poe2_tree.json"
    tree_path.write_text(
        json.dumps(
            {
                "nodes": {
                    "9001": {
                        "name": "Steel Skin",
                        "isKeystone": False,
                        "stats": ["+20 to Strength", "25% increased Armour", "+10% to all Elemental Resistances"],
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    jewels = [
        {
            "typeLine": "Emerald Jewel",
            "explicitMods": [
                "+15 to maximum Life",
                "+12% to Fire Resistance",
                "15% increased Armour and Evasion",
            ],
        }
    ]
    resolved = resolve_passives(
        hashes=[28492, 9001],
        jewels=jewels,
        tree_path=tree_path,
        notables_path=tmp_path / "missing_notables.json",
    )
    assert "Iron Reflexes" in resolved.active_keystones
    assert resolved.jewel_count == 1
    assert resolved.bonuses.str_bonus == 20
    assert resolved.bonuses.max_life == 15
    assert resolved.bonuses.fire_res == 22  # 10 all ele + 12 jewel
    assert resolved.bonuses.cold_res == 10
    assert resolved.bonuses.armour_pct == 40.0  # 25 tree + 15 jewel
    assert resolved.bonuses.evasion_pct == 15.0


def test_stat_aggregator_iron_reflexes_and_chaos_inoculation_conversions():
    """Verify pure compute_effective_stats converts Evasion -> Armour under Iron Reflexes and handles CI."""
    ev_chest = parse_poe2_item(
        """Item Class: Body Armours
Rarity: Rare
Wind Stride
Scout's Vest
--------
Evasion Rating: 500
--------
Item Level: 55
--------
+80 to maximum Life
+25% to Fire Resistance
"""
    )
    ar_helm = parse_poe2_item(
        """Item Class: Helmets
Rarity: Rare
Iron Brow
Greathelm
--------
Armour: 300
--------
Item Level: 55
--------
+40 to maximum Life
"""
    )
    assert ev_chest is not None and ar_helm is not None

    bonuses = PassiveBonuses(armour_pct=50.0, str_bonus=30, fire_res=10)
    base_weights = {"armour": 0.8, "evasion": 0.2, "max_life": 1.0}

    eff_ir = compute_effective_stats(
        {"Body Armour": ev_chest, "Helmet": ar_helm},
        passive_bonuses=bonuses,
        active_keystones=["Iron Reflexes"],
        act_penalty={"fire": -40, "cold": -40, "lightning": -40},
        base_stat_weights=base_weights,
    )
    # (300 Armour + 500 Evasion) * 1.50 = 1200 effective Armour, 0 Evasion!
    assert eff_ir.armour == 1200
    assert eff_ir.evasion == 0
    assert eff_ir.effective_stat_weights["evasion"] == eff_ir.effective_stat_weights["armour"] == 0.8
    assert eff_ir.res_totals["fire"] == -5  # 25 + 10 - 40

    # Chaos Inoculation sets max_life = 1, chaos_res = 100, and zeros max_life weight
    eff_ci = compute_effective_stats(
        {"Body Armour": ev_chest},
        active_keystones=["Chaos Inoculation"],
        base_stat_weights=base_weights,
    )
    assert eff_ci.max_life == 1
    assert eff_ci.res_totals["chaos"] == 100
    assert eff_ci.res_gaps["chaos"] == 0
    assert eff_ci.effective_stat_weights["max_life"] == 0.0

    # What-If swap works cleanly
    before, after = evaluate_what_if_swap(
        {"Helmet": ar_helm},
        slot="Helmet",
        candidate_item=ev_chest,
        active_keystones=["Iron Reflexes"],
    )
    assert after.armour > before.armour


def test_iron_reflexes_evasion_armour_equals_pure_armour_and_is_upgrade_not_downgrade():
    """With Iron Reflexes active, an Evasion/Hybrid armour scores identically to pure Armour and upgrades cleanly."""
    eq_plate = parse_poe2_item(
        """Item Class: Body Armours
Rarity: Rare
Old Plate
Full Plate
--------
Armour: 220
--------
Item Level: 48
--------
+45 to maximum Life
+18% to Fire Resistance
"""
    )
    pure_armour_upgrade = parse_poe2_item(
        """Item Class: Body Armours
Rarity: Rare
Titan Plate
Full Plate
--------
Armour: 600
--------
Item Level: 55
--------
+95 to maximum Life
+30% to Fire Resistance
"""
    )
    pure_evasion_upgrade = parse_poe2_item(
        """Item Class: Body Armours
Rarity: Rare
Phantom Garb
Scout's Vest
--------
Evasion Rating: 600
--------
Item Level: 55
--------
+95 to maximum Life
+30% to Fire Resistance
"""
    )
    hybrid_ar_ev_upgrade = parse_poe2_item(
        """Item Class: Body Armours
Rarity: Rare
Vanguard Coat
Scale Mail
--------
Armour: 300
Evasion Rating: 300
--------
Item Level: 55
--------
+95 to maximum Life
+30% to Fire Resistance
"""
    )
    assert all(
        x is not None for x in (eq_plate, pure_armour_upgrade, pure_evasion_upgrade, hybrid_ar_ev_upgrade)
    )
    assert (
        eq_plate is not None
        and pure_armour_upgrade is not None
        and pure_evasion_upgrade is not None
        and hybrid_ar_ev_upgrade is not None
    )

    profile = BuildProfile(
        character=CharacterSummary(name="TestHero", char_class="Duelist", level=55),
        stat_weights={
            "max_life": 1.0,
            "armour": 0.8,
            "evasion": 0.2,
            "energy_shield": 0.1,
            "fire_res": 1.0,
            "cold_res": 1.0,
            "lightning_res": 1.0,
        },
        res_totals={"fire": 20, "cold": 50, "lightning": 50, "chaos": 10},
        res_gaps={"fire": -55, "cold": -25, "lightning": -25, "chaos": -65},
        active_keystones=["Iron Reflexes"],
        effective_defenses={"armour": 1400, "evasion": 0, "energy_shield": 0},
    )
    gear = EquippedGearState(
        slots={"Body Armour": EquippedSlotItem(slot="Body Armour", item=eq_plate, stats=extract_item_stats(eq_plate))}
    )

    sc_ar = score_non_weapon_item(pure_armour_upgrade, profile)
    sc_ev = score_non_weapon_item(pure_evasion_upgrade, profile)
    sc_hyb = score_non_weapon_item(hybrid_ar_ev_upgrade, profile)
    # Under Iron Reflexes, 600 Evasion == 300 AR + 300 EV == 600 Armour!
    assert sc_ev == sc_ar == sc_hyb

    dec_ev = evaluate_locally(pure_evasion_upgrade, profile, gear)
    dec_hyb = evaluate_locally(hybrid_ar_ev_upgrade, profile, gear)
    assert dec_ev.result.verdict == Verdict.EQUIP
    assert dec_hyb.result.verdict == Verdict.EQUIP

    # Compact prompt & system prompts carry Iron Reflexes context
    payload = json.loads(
        build_compact_eval_payload(
            pure_evasion_upgrade, profile, gear.slots["Body Armour"], target_slot="Body Armour"
        )
    )
    assert payload["b"]["keystones"] == ["Iron Reflexes"]
    assert payload["b"]["eff_defs"]["armour"] == 1400
    assert "Iron Reflexes" in SYSTEM_PROMPT
    assert "Iron Reflexes" in JUDGE_SYSTEM_PROMPT
