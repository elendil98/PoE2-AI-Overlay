"""Unit tests for Passive Tree Diff Engine and AI Progression Roadmap payload."""

from __future__ import annotations

import json

from poe2_overlay.ai.prompts import (
    PROGRESSION_ROADMAP_SYSTEM_PROMPT,
    build_progression_roadmap_payload,
)
from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.models import (
    BuildProfile,
    CharacterSummary,
    EquippedGearState,
    EquippedSlotItem,
)
from poe2_overlay.core.stat_extractor import extract_item_stats
from poe2_overlay.tree_diff import (
    ResolvedNodeInfo,
    compute_tree_diff,
    diff_to_compact_dict,
)


def test_compute_tree_diff_separates_add_remove_matched_and_resolves_names() -> None:
    tree_data = {
        28492: ResolvedNodeInfo(
            id=28492,
            name="Iron Reflexes",
            kind="keystone",
            description="Converts all Evasion Rating to Armour",
        ),
        56349: ResolvedNodeInfo(
            id=56349,
            name="Chaos Inoculation",
            kind="keystone",
            description="Maximum Life is 1; Immune to Chaos Damage",
        ),
        116: ResolvedNodeInfo(
            id=116,
            name="Insightfulness",
            kind="notable",
            description="18% increased maximum Energy Shield",
            region="North (Witch/Sorceress)",
        ),
        55: ResolvedNodeInfo(
            id=55,
            name="Fast Acting Toxins",
            kind="notable",
            description="Damaging Ailments deal damage 12% faster",
            region="South-East (Duelist/Huntress)",
        ),
    }

    current_ids = [28492, 55, 1001, 1002]  # Iron Reflexes, Fast Acting Toxins, 2 minors
    target_ids = [28492, 56349, 116, 1001, 2001, 2002, 2003]  # shared: 28492, 1001

    diff = compute_tree_diff(current_ids, target_ids, tree_data=tree_data)
    assert diff.matched_count == 2
    assert diff.current_count == 4
    assert diff.target_count == 7

    assert [n.name for n in diff.to_add.keystones] == ["Chaos Inoculation"]
    assert [n.name for n in diff.to_add.notables] == ["Insightfulness"]
    assert diff.to_add.minor_count == 3

    assert diff.to_remove.extra_keystones == []
    assert [n.name for n in diff.to_remove.extra_notables] == ["Fast Acting Toxins"]
    assert diff.to_remove.extra_minors == 1

    # Compact dict for AI must contain resolved names/effects and NO bare node IDs
    compact = diff_to_compact_dict(diff)
    compact_str = json.dumps(compact)
    assert "Chaos Inoculation" in compact_str
    assert "Insightfulness" in compact_str
    assert "Fast Acting Toxins" in compact_str
    assert "56349" not in compact_str
    assert "28492" not in compact_str


def test_compute_tree_diff_loads_default_repo_keystones_and_notables() -> None:
    diff = compute_tree_diff(
        current_node_ids=[28492, 999991],
        target_node_ids=[28492, 56349, 116, 999992],
    )
    assert diff.matched_count == 1
    assert [n.name for n in diff.to_add.keystones] == ["Chaos Inoculation"]
    assert [n.name for n in diff.to_add.notables] == ["Insightfulness"]
    assert diff.to_add.minor_count == 1
    assert diff.to_remove.extra_minors == 1


def test_progression_roadmap_payload_contains_real_state_without_raw_ids() -> None:
    eq_item = parse_poe2_item(
        """Item Class: Two Hand Swords
Rarity: Rare
Grim Blade
Bastard Sword
--------
Physical Damage: 80-140
Attacks per Second: 1.40
--------
Item Level: 54
--------
+40% increased Physical Damage
"""
    )
    assert eq_item is not None
    profile = BuildProfile(
        character=CharacterSummary(name="TestHero", level=55, char_class="Warrior", ascendancy="Titan"),
        active_keystones=["Iron Reflexes"],
        res_gaps={"fire": -20, "cold": -45, "lightning": 5, "chaos": -75},
        attr_margins={"str": 30, "dex": 5, "int": 12},
    )
    gear = EquippedGearState(
        slots={
            "Weapon 1": EquippedSlotItem(
                slot="Weapon 1",
                item=eq_item,
                stats=extract_item_stats(eq_item),
                slot_score=150.0,
            )
        }
    )
    diff = compute_tree_diff(current_node_ids=[28492], target_node_ids=[28492, 56349, 116])
    payload_str = build_progression_roadmap_payload(profile, gear, diff)
    payload = json.loads(payload_str)

    assert payload["current_level"] == 55
    assert payload["active_keystones"] == ["Iron Reflexes"]
    assert "core_skills" in payload
    assert "allowed_weapon_classes" in payload
    assert payload["stat_gaps"]["res_gaps"] == {"fire": -20, "cold": -45, "chaos": -75}
    assert "Weapon 1" in payload["equipped_summary"]
    assert "56349" not in payload_str
    assert "to_add" in PROGRESSION_ROADMAP_SYSTEM_PROMPT
    assert "to_remove" in PROGRESSION_ROADMAP_SYSTEM_PROMPT
    assert "optional" in PROGRESSION_ROADMAP_SYSTEM_PROMPT
    assert "anoint" in PROGRESSION_ROADMAP_SYSTEM_PROMPT.lower()
    assert "long-term" in PROGRESSION_ROADMAP_SYSTEM_PROMPT.lower()


def test_parse_switchable_node_separates_base_and_class_variant() -> None:
    from poe2_overlay.sync.passive_tree_db import parse_pob2_tree_lua

    lua_sample = """return {
\tgroups={
\t\t[1048]={
\t\t\tx=0,
\t\t\ty=2000,
\t\t},
\t},
\tnodes={
\t\t[41210]={
\t\t\tgroup=1048,
\t\t\tisNotable=true,
\t\t\tisSwitchable=true,
\t\t\tname="Ricochet",
\t\t\toptions={
\t\t\t\tDuelist={
\t\t\t\t\tid=33858,
\t\t\t\t\tname="Armed to the Teeth",
\t\t\t\t\tstats={
\t\t\t\t\t\t[1]="15% increased Melee Damage",
\t\t\t\t\t\t[2]="15% increased Area of Effect while wielding a Two Handed Melee Weapon",
\t\t\t\t\t},
\t\t\t\t},
\t\t\t},
\t\t\tstats={
\t\t\t\t[1]="15% increased Projectile Damage",
\t\t\t\t[2]="Projectiles have 10% chance to Chain an additional time from terrain",
\t\t\t},
\t\t},
\t},
}"""
    db = parse_pob2_tree_lua(lua_sample, tree_version="1_0")
    assert len(db.notables) == 1
    n = db.notables[0]
    assert n.name == "Ricochet"
    assert n.stats[0] == "15% increased Projectile Damage"
    assert "Duelist" in n.class_variants
    assert n.class_variants["Duelist"]["name"] == "Armed to the Teeth"
    info = ResolvedNodeInfo(
        id=n.id,
        name=n.name,
        kind="notable",
        description="; ".join(n.stats),
        class_variants=n.class_variants,
    )
    duelist_info = info.for_class("Duelist")
    assert duelist_info.name == "Armed to the Teeth"
    assert "Melee Damage" in duelist_info.description


def test_roadmap_payload_uses_duelist_variant_armed_to_the_teeth_not_ricochet() -> None:
    profile = BuildProfile(
        character=CharacterSummary(name="TestHero", level=55, char_class="Duelist"),
        active_keystones=["Iron Reflexes"],
    )
    gear = EquippedGearState(slots={})
    # Deliberately omit char_class in compute_tree_diff to prove payload applies for_class() too
    diff = compute_tree_diff(current_node_ids=[41210], target_node_ids=[28492])
    payload_str = build_progression_roadmap_payload(profile, gear, diff)
    assert "Armed to the Teeth" in payload_str
    assert "Melee Damage" in payload_str
    assert "Two Handed Melee Weapon" in payload_str
    assert "Ricochet" not in payload_str

    # And direct compute_tree_diff(..., char_class="Duelist") also resolves properly
    diff_duelist = compute_tree_diff(current_node_ids=[41210], target_node_ids=[28492], char_class="Duelist")
    assert [n.name for n in diff_duelist.to_remove.extra_notables] == ["Armed to the Teeth"]


def test_reconcile_progression_roadmap_moves_contradictory_remove_to_optional() -> None:
    from poe2_overlay.sync.build_advisor import (
        ProgressionNodeAdvice,
        ProgressionRoadmap,
        reconcile_progression_roadmap,
    )

    roadmap = ProgressionRoadmap(
        summary="Test roadmap",
        to_remove=[
            ProgressionNodeAdvice(
                node="Iron Reflexes",
                reason="Keystone that converts evasion to armour; should not be removed.",
            ),
            ProgressionNodeAdvice(
                node="Dead Node",
                reason="No synergy with your Two-Handed Sword build.",
            ),
            ProgressionNodeAdvice(
                node="Blade Catcher",
                reason="Provides strong crit defense; worth keeping for mapping.",
            ),
        ],
        optional=[
            ProgressionNodeAdvice(
                node="Blade Catcher",
                reason="Already listed in optional.",
            ),
        ],
    )
    fixed = reconcile_progression_roadmap(roadmap)
    assert [x.node for x in fixed.to_remove] == ["Dead Node"]
    assert [x.node for x in fixed.optional] == ["Blade Catcher", "Iron Reflexes"]
