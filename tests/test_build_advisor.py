"""Unit tests for Build Advisor, Blueprint persistence, upgrade goals, and prompt injection."""

import json

from poe2_overlay.ai.prompts import build_compact_eval_payload
from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.models import BuildBlueprint, ReferenceBuild
from poe2_overlay.sync.build_advisor import url_to_reference_build
from poe2_overlay.sync.gear_manager import GearManager
from poe2_overlay.sync.profile_builder import create_sample_stormlord_import


def test_url_to_reference_build():
    ref = url_to_reference_build(
        "https://mobalytics.gg/poe-2/builds/imortilize-storm-lord-duelist"
    )
    assert ref.source == "mobalytics.gg"
    assert "Storm Lord Duelist" in ref.title
    assert ref.url == "https://mobalytics.gg/poe-2/builds/imortilize-storm-lord-duelist"


def test_blueprint_persistence_upgrade_goals_and_compact_prompt(tmp_path):
    gm = GearManager(profiles_dir=tmp_path / "profiles", active_profile="Dervorin")
    gm.import_build(create_sample_stormlord_import())

    bp = BuildBlueprint(
        mode="flexible",
        core_skills=["Charged Slash", "War Banner"],
        reference_builds=[
            ReferenceBuild(
                title="[1.0] Stormlord Duelist",
                url="https://mobalytics.gg/poe-2/builds/imortilize-storm-lord-duelist",
                source="mobalytics.gg",
            )
        ],
        summary="2H Sword Phys/Lightning melee centered on Charged Slash.",
        passive_priorities=["2H Sword & Melee Damage", "Attack Speed & Electrocute"],
        slot_targets={
            "Weapon 1": ["High pDPS", "Flat Lightning", "Attack Speed"],
            "Ring 2": ["Maximum Life", "Cold Res", "Flat Lightning"],
            "Belt": ["Maximum Life", "Chaos Res", "Cold Res"],
        },
        recommended_weights={"weapon_lightning_dps": 0.98, "attack_speed": 0.92},
    )

    gm.apply_blueprint(bp)
    assert gm.blueprint is not None
    assert (tmp_path / "profiles" / "Dervorin" / "build_blueprint.json").exists()
    assert gm.profile is not None
    assert gm.profile.stat_weights["weapon_lightning_dps"] == 0.98
    assert "Charged Slash" in gm.profile.character.skills

    # Reloading same profile preserves Blueprint
    gm2 = GearManager(profiles_dir=tmp_path / "profiles", active_profile="Dervorin")
    assert gm2.blueprint is not None
    assert gm2.blueprint.mode == "flexible"

    # Upgrade goals should include Cold Res gap + Blueprint targets for weakest slots
    goals = gm2.get_upgrade_goals(limit=3)
    assert len(goals) >= 2
    assert any("Cold Res" in g for g in goals)
    assert any("look for" in g for g in goals)

    # Compact AI prompt includes mode and slot_goal while staying compact
    cand_ring = parse_poe2_item(
        "Item Class: Rings\nRarity: Rare\nStorm Coil\nSapphire Ring\n--------\nItem Level: 78\n--------\n+75 to maximum Life\n+24% to Cold Resistance"
    )
    assert cand_ring is not None
    payload_str = build_compact_eval_payload(
        item=cand_ring,
        profile=gm2.profile,
        equipped_slot=gm2.gear.slots.get("Ring 2"),
        blueprint=gm2.blueprint,
        target_slot="Ring 2",
    )
    assert len(payload_str) < 1000
    parsed_payload = json.loads(payload_str)
    assert parsed_payload["b"]["mode"] == "flexible"
    assert parsed_payload["b"]["slot_goal"] == ["Maximum Life", "Cold Res", "Flat Lightning"]


def test_class_skills_catalog_loads_all_poe2_classes():
    from poe2_overlay.config import load_class_skills

    catalog = load_class_skills()
    for cls in ("Duelist", "Warrior", "Ranger", "Huntress", "Monk", "Mercenary", "Sorceress", "Witch", "Druid"):
        assert cls in catalog
        assert len(catalog[cls]) >= 8
    assert "Charged Slash" in catalog["Duelist"]


def test_blueprint_weapon_style_updates_weapon_constraints(tmp_path):
    from poe2_overlay.core.models import BuildTraits

    gm = GearManager(profiles_dir=tmp_path / "profiles", active_profile="Dervorin")
    gm.import_build(create_sample_stormlord_import())

    bp_2h = BuildBlueprint(
        mode="flexible",
        core_skills=["Charged Slash"],
        traits=BuildTraits(
            weapon_style="Two-Handed",
            damage_types=["Physical", "Lightning"],
            ailments=["Electrocute"],
            defenses=["Life", "Armour"],
            excluded_traits=["Bleed"],
        ),
    )
    gm.apply_blueprint(bp_2h)
    assert gm.profile is not None
    assert "Two Hand Maces" in gm.profile.weapon_constraints.allowed_classes
    assert "Quarterstaves" in gm.profile.weapon_constraints.rejected_classes
    assert "One Hand Swords" in gm.profile.weapon_constraints.rejected_classes

    bp_1h = BuildBlueprint(
        mode="flexible",
        core_skills=["Charged Slash"],
        traits=BuildTraits(weapon_style="One-Handed + Shield"),
    )
    gm.apply_blueprint(bp_1h)
    assert "One Hand Swords" in gm.profile.weapon_constraints.allowed_classes
    assert "Two Hand Swords" in gm.profile.weapon_constraints.rejected_classes


def test_parse_pob2_tree_lua_and_local_rag_exclusion():
    from poe2_overlay.core.models import BuildTraits
    from poe2_overlay.sync.passive_tree_db import find_relevant_notables, parse_pob2_tree_lua

    sample_lua = """return {
\tgroups={
\t\t[682]={
\t\t\tx=1800,
\t\t\ty=3200
\t\t},
\t\t[683]={
\t\t\tx=-2000,
\t\t\ty=2000
\t\t}
\t},
\tnodes={
\t\t[46565]={
\t\t\tgroup=682,
\t\t\tisNotable=true,
\t\t\tname="Spirit of Daresso",
\t\t\tstats={
\t\t\t\t[1]="Sword Skills used from Ready Stance have 20% chance to be Echoed"
\t\t\t}
\t\t},
\t\t[99999]={
\t\t\tgroup=683,
\t\t\tisNotable=true,
\t\t\tname="Crimson Bleeder",
\t\t\tstats={
\t\t\t\t[1]="30% increased Bleeding magnitude with Two Handed Swords"
\t\t\t}
\t\t}
\t}
}"""
    db = parse_pob2_tree_lua(sample_lua, tree_version="1_0")
    assert db.tree_version == "1_0"
    assert len(db.notables) == 2

    traits = BuildTraits(
        weapon_style="Two-Handed",
        damage_types=["Physical", "Lightning"],
        ailments=["Electrocute"],
        excluded_traits=["Bleed"],
    )
    picks = find_relevant_notables(db, ["Charged Slash"], traits)
    names = [n.name for n in picks]
    assert "Spirit of Daresso" in names
    assert "Crimson Bleeder" not in names
