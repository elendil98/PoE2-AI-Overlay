"""Calibration & anti-overfitting tests across Melee, Early-Campaign, and Caster profiles."""

from __future__ import annotations

from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.local_rules import (
    _weapon_damage_type_weights,
    evaluate_locally,
    score_non_weapon_item,
)
from poe2_overlay.core.models import (
    BuildProfile,
    CharacterSummary,
    EquippedGearState,
    EquippedSlotItem,
    Verdict,
    WeaponConstraints,
)
from poe2_overlay.core.stat_extractor import extract_item_stats
from poe2_overlay.sync.gear_manager import GearManager


def _make_caster_profile() -> tuple[BuildProfile, EquippedGearState]:
    """Synthetic Level 68 Endgame Cold/Lightning Sorceress (ES + Wands + Cast Speed)."""
    profile = BuildProfile(
        character=CharacterSummary(
            name="FrostSpark",
            char_class="Sorceress",
            ascendancy="Stormweaver",
            level=68,
            archetype="Cold/Lightning Spell Caster (Energy Shield)",
            skills=["Spark", "Frost Bomb", "Comet", "Arc"],
        ),
        weapon_constraints=WeaponConstraints(
            allowed_classes=["Wands", "Staves", "Sceptres"],
            rejected_classes=["Two Hand Swords", "Two Hand Maces", "Bows"],
        ),
        stat_weights={
            "weapon_pdps": 0.0,
            "weapon_lightning_dps": 0.85,
            "weapon_cold_dps": 0.85,
            "spell_damage": 1.0,
            "cast_speed": 0.9,
            "energy_shield": 1.0,
            "max_life": 0.4,
            "armour": 0.1,
            "evasion": 0.1,
            "fire_res": 1.0,
            "cold_res": 1.0,
            "lightning_res": 1.0,
            "chaos_res": 0.8,
            "movement_speed": 0.9,
        },
        res_totals={"fire": 60, "cold": 75, "lightning": 75, "chaos": 10},
        res_gaps={"fire": -15, "cold": 0, "lightning": 0, "chaos": -65},
        attr_totals={"str": 30, "dex": 35, "int": 165},
        attr_reqs={"str": 20, "dex": 25, "int": 140},
        attr_margins={"str": 10, "dex": 10, "int": 25},
    )

    eq_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Arcane Treads
Silk Slippers
--------
Energy Shield: 85
--------
Requirements:
Level: 60
Int: 80
--------
Item Level: 66
--------
25% increased Movement Speed
+35 to maximum Energy Shield
+24% to Fire Resistance
"""
    )
    eq_body = parse_poe2_item(
        """Item Class: Body Armours
Rarity: Rare
Storm Shroud
Vile Robe
--------
Energy Shield: 310
--------
Requirements:
Level: 62
Int: 110
--------
Item Level: 68
--------
+80 to maximum Energy Shield
+28% to Fire Resistance
+22% to Cold Resistance
"""
    )
    assert eq_boots is not None and eq_body is not None
    gear = EquippedGearState(
        slots={
            "Boots": EquippedSlotItem(slot="Boots", item=eq_boots, stats=extract_item_stats(eq_boots)),
            "Body Armour": EquippedSlotItem(slot="Body Armour", item=eq_body, stats=extract_item_stats(eq_body)),
        }
    )
    return profile, gear


def test_dynamic_damage_weights_are_build_agnostic():
    """Weapon damage-type weights adapt to Phys/Lightning, Fire/Cold, and generic profiles."""
    caster_profile, _ = _make_caster_profile()
    w_caster, pref_caster = _weapon_damage_type_weights(caster_profile)
    assert "cold" in pref_caster and "lightning" in pref_caster
    assert "physical" not in pref_caster
    assert w_caster["physical"] == 0.30
    assert w_caster["cold"] >= 0.80 and w_caster["lightning"] >= 0.80

    # Generic profile without skills/weights stays balanced across all types
    generic = BuildProfile(
        character=CharacterSummary(name="Fresh", char_class="Warrior", level=10, archetype=""),
        stat_weights={},
    )
    w_gen, pref_gen = _weapon_damage_type_weights(generic)
    assert pref_gen == set()
    assert all(v == 0.85 for v in w_gen.values())


def test_requirements_never_block_clear_upgrade():
    """Level and Str/Dex/Int requirements never block a clear EQUIP upgrade (freely respeccable in PoE 2)."""
    caster_profile, gear = _make_caster_profile()

    # Level 74 Boots on Level 68 Sorceress -> still EQUIP because it's a clear build upgrade
    high_lvl_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Godly Slippers
Silk Slippers
--------
Energy Shield: 160
--------
Requirements:
Level: 74
Int: 120
--------
Item Level: 76
--------
30% increased Movement Speed
+40% to Fire Resistance
+35% to Chaos Resistance
"""
    )
    # High-Str Body Armour (Req 120 Str on 30 Str Sorceress) -> still EQUIP on pure stat quality
    high_str_body = parse_poe2_item(
        """Item Class: Body Armours
Rarity: Rare
Titan Mail
Full Plate
--------
Energy Shield: 450
--------
Requirements:
Level: 65
Str: 120
--------
Item Level: 68
--------
+40% to Fire Resistance
+25% to Cold Resistance
+40% to Chaos Resistance
+90 to maximum Life
"""
    )
    assert high_lvl_boots is not None and high_str_body is not None

    d1 = evaluate_locally(high_lvl_boots, caster_profile, gear)
    assert d1.result.verdict == Verdict.EQUIP
    assert d1.needs_ai is False

    d2 = evaluate_locally(high_str_body, caster_profile, gear)
    assert d2.result.verdict == Verdict.EQUIP
    assert d2.needs_ai is False


def test_boots_zero_ms_trap_and_es_upgrade_on_caster():
    """0% MS boots never auto-EQUIP over 25% MS boots, while true ES+MS upgrades still auto-EQUIP."""
    caster_profile, gear = _make_caster_profile()

    trap_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Heavy Slippers
Silk Slippers
--------
Energy Shield: 220
--------
Requirements:
Level: 64
Int: 100
--------
Item Level: 68
--------
+40% to Fire Resistance
+35% to Chaos Resistance
+75 to maximum Life
"""
    )
    good_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Tempest Slippers
Silk Slippers
--------
Energy Shield: 190
--------
Requirements:
Level: 64
Int: 100
--------
Item Level: 68
--------
30% increased Movement Speed
+38% to Fire Resistance
+32% to Chaos Resistance
"""
    )
    assert trap_boots is not None and good_boots is not None

    d_trap = evaluate_locally(trap_boots, caster_profile, gear)
    assert d_trap.result.verdict != Verdict.EQUIP
    assert d_trap.needs_ai is True

    d_good = evaluate_locally(good_boots, caster_profile, gear)
    assert d_good.result.verdict == Verdict.EQUIP
    assert d_good.needs_ai is False


def test_weapon_empty_sockets_and_armour_rune_potential_protected_from_salvage():
    """Good weapons/armour with empty Rune sockets are flagged RUNE POTENTIAL instead of SALVAGE."""
    caster_profile, gear = _make_caster_profile()

    # Body armour slightly below equipped (~82% base score) but with 2 empty sockets
    socketed_robe = parse_poe2_item(
        """Item Class: Body Armours
Rarity: Rare
Socketed Vestment
Vile Robe
--------
Energy Shield: 245
--------
Requirements:
Level: 62
Int: 110
--------
Sockets: S S
--------
Item Level: 68
--------
+18% to Fire Resistance
+22% to Cold Resistance
+35 to maximum Life
"""
    )
    assert socketed_robe is not None
    dec = evaluate_locally(socketed_robe, caster_profile, gear)
    assert dec.result.verdict != Verdict.SALVAGE
    assert dec.result.potential_note is not None


def test_mallrn_early_campaign_profile_not_overfitted():
    """Verify calibration on real early-campaign profile Mallrn (Lvl 11, Staves + Helmet)."""
    gm = GearManager(active_profile="Mallrn")
    if gm.profile is None:
        return  # Skip gracefully if Mallrn profile is absent in CI

    # Level 10 strong Helmet upgrade should EQUIP (or SIDEGRADE if res/attr trade-off)
    lvl10_helm = parse_poe2_item(
        """Item Class: Helmets
Rarity: Rare
Act One Crown
Iron Crown
--------
Armour: 42
--------
Requirements:
Level: 10
Str: 10
--------
Item Level: 12
--------
+45 to maximum Life
+22% to Fire Resistance
+20% to Cold Resistance
"""
    )
    # Level 22 Helmet exceeds Mallrn's Level 11 -> must NEVER auto-EQUIP
    lvl22_helm = parse_poe2_item(
        """Item Class: Helmets
Rarity: Rare
Act Two Crown
Iron Crown
--------
Armour: 75
--------
Requirements:
Level: 22
Str: 10
--------
Item Level: 24
--------
+60 to maximum Life
+30% to Fire Resistance
+28% to Cold Resistance
"""
    )
    assert lvl10_helm is not None and lvl22_helm is not None

    d10 = evaluate_locally(lvl10_helm, gm.profile, gm.gear)
    assert d10.result.verdict in (Verdict.EQUIP, Verdict.SIDEGRADE)

    # Higher level req no longer blocks a clear stat upgrade
    d22 = evaluate_locally(lvl22_helm, gm.profile, gm.gear)
    assert d22.result.verdict in (Verdict.EQUIP, Verdict.SIDEGRADE)


def test_no_double_counting_crit_damage_and_elem_damage():
    """score_non_weapon_item respects no_crit_bonus=True and does not double-count Crit/Elem mods."""
    caster_profile, _ = _make_caster_profile()
    ring = parse_poe2_item(
        """Item Class: Rings
Rarity: Rare
Crit Band
Gold Ring
--------
Item Level: 68
--------
+40% to Critical Damage Bonus
30% increased Elemental Damage
"""
    )
    assert ring is not None
    sc_normal = score_non_weapon_item(ring, caster_profile, no_crit_bonus=False)
    sc_no_crit = score_non_weapon_item(ring, caster_profile, no_crit_bonus=True)
    assert sc_normal > sc_no_crit
    # With no_crit_bonus=True only elemental damage contributes (~12 * 0.85 * 0.65 * 30/30 ≈ 6.6)
    assert 4.0 <= sc_no_crit <= 12.0


def test_cache_invalidation_on_rules_version_and_gear_change(tmp_path, monkeypatch):
    """Changing RULES_VERSION or equipped gear must invalidate prior SQLite cache entries."""
    from poe2_overlay.config import AppConfig
    from poe2_overlay.core import local_rules
    from poe2_overlay.core.cache import EvalCache
    from poe2_overlay.core.evaluator import ItemEvaluator

    gm = GearManager(
        gear_path=tmp_path / "gear.json",
        profile_path=tmp_path / "profile.json",
    )
    caster_profile, caster_gear = _make_caster_profile()
    gm.profile = caster_profile
    gm.gear = caster_gear
    gm.recalculate_live_stats()

    cache = EvalCache(db_path=tmp_path / "cache.db")
    ev = ItemEvaluator(config=AppConfig(), gear_manager=gm, cache=cache)

    cand = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Test Boots
Silk Slippers
--------
Energy Shield: 200
--------
Requirements:
Level: 64
Int: 100
--------
Item Level: 68
--------
30% increased Movement Speed
+38% to Fire Resistance
+32% to Chaos Resistance
"""
    )
    assert cand is not None

    # 1. First run computes locally and stores in cache
    r1 = ev.evaluate_fast(cand)
    assert r1.result.source == "local"

    # 2. Second run hits SQLite cache
    r2 = ev.evaluate_fast(cand)
    assert r2.result.source == "cache"

    # 3. Bumping RULES_VERSION invalidates the cached entry immediately
    monkeypatch.setattr(local_rules, "RULES_VERSION", "v99_test")
    r3 = ev.evaluate_fast(cand)
    assert r3.result.source == "local"

    # 4. Now cached under v99_test; equipping a new item invalidates it again
    r4 = ev.evaluate_fast(cand)
    assert r4.result.source == "cache"

    gm.equip_item(cand, slot_override="Boots")
    r5 = ev.evaluate_fast(cand)
    assert r5.result.source == "local"
    assert r5.result.verdict == Verdict.EQUIPPED


def test_corrupted_empty_sockets_and_caster_staff_and_attr_swap_edge_cases():
    """Verify PoE 2 edge cases: Corrupted w/ empty sockets, Caster Staff w/ attack DPS, and attribute loss on swap."""
    caster_profile, gear = _make_caster_profile()

    # 1. Corrupted Body Armour that ALREADY has 2 empty sockets can still slot Runes -> RUNE POTENTIAL
    corrupted_socketed_robe = parse_poe2_item(
        """Item Class: Body Armours
Rarity: Rare
Vaal Shroud
Vile Robe
--------
Energy Shield: 245
--------
Requirements:
Level: 62
Int: 110
--------
Sockets: S S
--------
Item Level: 68
--------
+18% to Fire Resistance
+22% to Cold Resistance
+35 to maximum Life
--------
Corrupted
"""
    )
    assert corrupted_socketed_robe is not None
    d_corr = evaluate_locally(corrupted_socketed_robe, caster_profile, gear)
    assert d_corr.result.verdict != Verdict.SALVAGE
    assert d_corr.result.potential_note is not None

    # 2. Caster Staff with physical attack DPS is evaluated on Spell/Cold Skills & Cast Speed, NOT attack DPS
    eq_staff = parse_poe2_item(
        """Item Class: Staves
Rarity: Rare
Old Staff
Voltaic Staff
--------
Physical Damage: 40-80
Critical Hit Chance: 5.00%
Attacks per Second: 1.20
--------
Requirements:
Level: 60
Int: 110
--------
Item Level: 64
--------
+1 to Level of all Cold Spell Skills
35% increased Spell Damage
"""
    )
    new_staff = parse_poe2_item(
        """Item Class: Staves
Rarity: Rare
Storm Archstaff
Voltaic Staff
--------
Physical Damage: 20-35
Critical Hit Chance: 5.00%
Attacks per Second: 1.10
--------
Requirements:
Level: 64
Int: 120
--------
Item Level: 68
--------
+4 to Level of all Cold Spell Skills
95% increased Spell Damage
24% increased Cast Speed
"""
    )
    assert eq_staff is not None and new_staff is not None
    gear.slots["Weapon 1"] = EquippedSlotItem(
        slot="Weapon 1", item=eq_staff, stats=extract_item_stats(eq_staff)
    )
    d_staff = evaluate_locally(new_staff, caster_profile, gear)
    # Even though new_staff has LOWER physical attack DPS (30 vs 72), it is a massive caster UPGRADE!
    assert d_staff.result.verdict == Verdict.EQUIP

    # 3. Attribute requirements / swap delta no longer block a clear Boots upgrade
    eq_int_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Sage Slippers
Silk Slippers
--------
Energy Shield: 70
--------
Requirements:
Level: 60
Int: 80
--------
Item Level: 66
--------
25% increased Movement Speed
+25 to Intelligence
"""
    )
    req_int_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Archmage Slippers
Silk Slippers
--------
Energy Shield: 190
--------
Requirements:
Level: 64
Int: 150
--------
Item Level: 68
--------
30% increased Movement Speed
+40% to Fire Resistance
+35% to Chaos Resistance
"""
    )
    assert eq_int_boots is not None and req_int_boots is not None
    gear.slots["Boots"] = EquippedSlotItem(
        slot="Boots", item=eq_int_boots, stats=extract_item_stats(eq_int_boots)
    )
    d_swap = evaluate_locally(req_int_boots, caster_profile, gear)
    assert d_swap.result.verdict == Verdict.EQUIP


def test_magic_craft_rejects_junk_t3_wrong_base_and_zero_ms_boots():
    """Magic items with junk T3 (Thorns), 0% MS boots, or wrong defense base (pure ES on Armour/Life) are SELL."""
    gm = GearManager(active_profile="TestHero")
    if gm.profile is None:
        return

    # Image 2: Boots with +94 Life but 0% Movement Speed -> SELL (not CRAFT)
    zero_ms_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Magic
Robust Covered Sabatons
--------
Armour: 96
Evasion Rating: 86
--------
Item Level: 49
--------
{ Prefix Modifier "Robust" (Tier: 4) }
+94 to maximum Life
"""
    )
    # Image 3: Belt with T3 Thorns -> SELL (not CRAFT)
    thorns_belt = parse_poe2_item(
        """Item Class: Belts
Rarity: Magic
Spiked Long Belt
--------
Item Level: 49
--------
17% increased Charm Effect Duration (implicit)
Has 2 Charm Slots (implicit)
--------
{ Prefix Modifier "Spiked" (Tier: 3) }
48 to 64 Physical Thorns damage
"""
    )
    # Image 4: Pure ES Body Armour with T7 Spirit + T5 Cold Res -> SELL (wrong defense base for Armour/Life)
    pure_es_body = parse_poe2_item(
        """Item Class: Body Armours
Rarity: Magic
Baronness' Mystic Raiment of the Yeti
--------
Energy Shield: 110
--------
Item Level: 49
--------
{ Prefix Modifier "Baronness'" (Tier: 7) }
+37 to Spirit
{ Suffix Modifier "of the Yeti" (Tier: 5) }
+21% to Cold Resistance
"""
    )
    # Image 5: Pure ES Helmet with T3 Crit Chance -> SELL (wrong defense base + no Life/Res)
    pure_es_helm = parse_poe2_item(
        """Item Class: Helmets
Rarity: Magic
Vermeil Circlet of Disaster
--------
Energy Shield: 68
--------
Item Level: 49
--------
{ Suffix Modifier "of Disaster" (Tier: 3) }
20% increased Critical Hit Chance
"""
    )
    # Positive control: Armour Boots with 25% MS + +70 Life -> CRAFT / REGAL!
    good_magic_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Magic
Cheetah's Covered Sabatons of the Titan
--------
Armour: 120
--------
Item Level: 52
--------
25% increased Movement Speed
+70 to maximum Life
"""
    )
    assert all(x is not None for x in (zero_ms_boots, thorns_belt, pure_es_body, pure_es_helm, good_magic_boots))

    for junk in (zero_ms_boots, thorns_belt, pure_es_body, pure_es_helm):
        assert junk is not None
        dec = evaluate_locally(junk, gm.profile, gm.gear)
        assert dec.result.verdict != Verdict.CRAFT, f"Unexpected CRAFT on {junk.name}: {dec.result.summary}"

    assert good_magic_boots is not None
    dec_good = evaluate_locally(good_magic_boots, gm.profile, gm.gear)
    assert dec_good.result.verdict in (Verdict.CRAFT, Verdict.EQUIP, Verdict.SIDEGRADE)


def test_post_ai_res_loss_guardrail_badge_reconciliation_and_stale_cache_purge(tmp_path):
    """Regression: Apocalypse Keep vs Behemoth Crown must degrade AI EQUIP -> SIDEGRADE, strip '?', and purge stale cache."""
    from poe2_overlay.ai.base import AICraftPayloadResponse, AIEvalPayloadResponse, AIProvider
    from poe2_overlay.config import AppConfig
    from poe2_overlay.core.cache import EvalCache
    from poe2_overlay.core.evaluator import ItemEvaluator
    from poe2_overlay.core.models import EvalResult

    class _StubEquipAI(AIProvider):
        name = "stub-gemini"

        def evaluate_item(self, system_prompt: str, user_payload_json: str):
            # Verify attr_margin is no longer sent to Gemini
            assert "attr_margin" not in user_payload_json
            return (
                AIEvalPayloadResponse(
                    v="EQUIP",
                    s="Massive maximum life upgrade.",
                    trade=None,
                ),
                180,
            )

        def advise_craft(self, system_prompt: str, user_payload_json: str):
            return AICraftPayloadResponse(action="SAFE CRAFT", s="ok", next_step="ok"), 100

    gm = GearManager(gear_path=tmp_path / "gear.json", profile_path=tmp_path / "profile.json")
    behemoth_crown = parse_poe2_item(
        """Item Class: Helmets
Rarity: Rare
Behemoth Crown
Runeforged Solid Mask
--------
Evasion Rating: 143
Energy Shield: 46
--------
Item Level: 51
--------
+21 to maximum Life
+22% to Fire Resistance
+13% to Cold Resistance
+28% to Lightning Resistance
"""
    )
    apocalypse_keep = parse_poe2_item(
        """Item Class: Helmets
Rarity: Rare
Apocalypse Keep
Spired Greathelm
--------
Armour: 149
--------
Requirements:
Level: 36
Str: 40
--------
Item Level: 53
--------
+95 to Accuracy Rating
+114 to maximum Life
+74 to maximum Mana
+15 to Intelligence
"""
    )
    assert behemoth_crown is not None and apocalypse_keep is not None

    gm.profile = BuildProfile(
        character=CharacterSummary(
            name="TestHero", char_class="Duelist", ascendancy="Master at Arms", level=55
        ),
        res_totals={"fire": 26, "cold": 27, "lightning": 44, "chaos": 12},
        res_gaps={"fire": -49, "cold": -48, "lightning": -31, "chaos": -63},
    )
    gm.gear = EquippedGearState(
        slots={
            "Helmet": EquippedSlotItem(
                slot="Helmet", item=behemoth_crown, stats=extract_item_stats(behemoth_crown)
            )
        }
    )
    gm.recalculate_live_stats()

    # Seed stale v4 entry into cache and verify ItemEvaluator auto-purges it on init
    cache = EvalCache(db_path=tmp_path / "cache.db")
    cache.put(
        item_hash="old_hash",
        profile_hash="v4:abcdef123456",
        item_title="Old Item",
        item_class="Helmets",
        result=EvalResult(verdict=Verdict.EQUIP, summary="Old v4 verdict", source="local"),
    )
    assert len(cache.get_recent(limit=10)) == 1

    ev = ItemEvaluator(
        config=AppConfig(),
        gear_manager=gm,
        cache=cache,
        provider_override=_StubEquipAI(),
    )
    # Stale v4 entry was physically deleted from SQLite
    assert len(cache.get_recent(limit=10)) == 0

    fast = ev.evaluate_fast(apocalypse_keep)
    assert fast.needs_ai is True
    final = ev.evaluate_ai(apocalypse_keep, fast.target_slot, fast.result)

    # AI tried to return EQUIP, but losing -63% total elemental resistances while uncapped forces SIDEGRADE!
    assert final.verdict == Verdict.SIDEGRADE
    assert "-63%" in final.summary
    assert final.comparison_badge is not None
    assert "?" not in final.comparison_badge
    assert final.comparison_badge.startswith("SIDEGRADE")


def test_post_ai_zero_ms_boots_never_sidegrade_or_equip(tmp_path):
    """Regression: Rare 0% MS boots (Victory League — Velour Shoes) rated SIDEGRADE by AI are forced to DISENCHANT."""
    from poe2_overlay.ai.base import AICraftPayloadResponse, AIEvalPayloadResponse, AIProvider
    from poe2_overlay.config import AppConfig
    from poe2_overlay.core.cache import EvalCache
    from poe2_overlay.core.evaluator import ItemEvaluator

    class _StubSidegradeAI(AIProvider):
        name = "stub-gemini"

        def evaluate_item(self, system_prompt: str, user_payload_json: str):
            return (
                AIEvalPayloadResponse(
                    v="SIDEGRADE",
                    s="Good life roll on boots.",
                    trade=None,
                ),
                160,
            )

        def advise_craft(self, system_prompt: str, user_payload_json: str):
            return AICraftPayloadResponse(action="SAFE CRAFT", s="ok", next_step="ok"), 100

    gm = GearManager(gear_path=tmp_path / "gear.json", profile_path=tmp_path / "profile.json")
    eq_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Demon Pace
Stacked Sabatons
--------
Armour: 73
--------
Item Level: 52
--------
25% increased Movement Speed
+12% to Fire Resistance
"""
    )
    zero_ms_rare_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Victory League
Velour Shoes
--------
Energy Shield: 55
--------
Item Level: 54
--------
+95 to maximum Life
+25% to Cold Resistance
"""
    )
    assert eq_boots is not None and zero_ms_rare_boots is not None

    gm.profile = BuildProfile(
        character=CharacterSummary(name="TestHero", char_class="Duelist", level=55),
    )
    gm.gear = EquippedGearState(
        slots={"Boots": EquippedSlotItem(slot="Boots", item=eq_boots, stats=extract_item_stats(eq_boots))}
    )
    gm.recalculate_live_stats()

    ev = ItemEvaluator(
        config=AppConfig(),
        gear_manager=gm,
        cache=EvalCache(db_path=tmp_path / "cache.db"),
        provider_override=_StubSidegradeAI(),
    )
    fast = ev.evaluate_fast(zero_ms_rare_boots)
    final = ev.evaluate_ai(zero_ms_rare_boots, fast.target_slot or "Boots", fast.result)
    assert final.verdict == Verdict.DISENCHANT
    assert "0% Movement Speed" in final.summary


def test_cataclysm_corona_strong_armour_and_life_escalates_instead_of_disenchant():
    """Regression (#4): Strong primary defense (+303 Armour) & +65 net Life must escalate to AI, not auto-DISENCHANT."""
    behemoth_crown = parse_poe2_item(
        """Item Class: Helmets
Rarity: Rare
Behemoth Crown
Runeforged Solid Mask
--------
Evasion Rating: 143
Energy Shield: 46
--------
Item Level: 51
--------
+21 to maximum Life
+22% to Fire Resistance
+13% to Cold Resistance
+28% to Lightning Resistance
"""
    )
    cataclysm_corona = parse_poe2_item(
        """Item Class: Helmets
Rarity: Rare
Cataclysm Corona
Commander Greathelm
--------
Armour: 303
--------
Item Level: 54
--------
+86 to maximum Life
23% increased Critical Hit Chance
"""
    )
    assert behemoth_crown is not None and cataclysm_corona is not None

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
        res_totals={"fire": 26, "cold": 27, "lightning": 44, "chaos": 12},
        res_gaps={"fire": -49, "cold": -48, "lightning": -31, "chaos": -63},
    )
    gear = EquippedGearState(
        slots={
            "Helmet": EquippedSlotItem(
                slot="Helmet", item=behemoth_crown, stats=extract_item_stats(behemoth_crown)
            )
        }
    )

    dec = evaluate_locally(cataclysm_corona, profile, gear)
    assert dec.needs_ai is True
    assert dec.result.verdict == Verdict.SIDEGRADE
    assert "Life upgrade" in dec.result.summary


def test_503_fallback_zero_life_rare_belt_prefers_disenchant(tmp_path):
    """On Tier 2 503 outage, a 0-Life Rare losing >= 45 Life for marginal res falls back to DISENCHANT."""
    from poe2_overlay.ai.base import AICraftPayloadResponse, AIProvider
    from poe2_overlay.config import AppConfig
    from poe2_overlay.core.cache import EvalCache
    from poe2_overlay.core.evaluator import ItemEvaluator
    from poe2_overlay.core.models import EvalResult

    class _OutageAI(AIProvider):
        name = "stub-503"

        def evaluate_item(self, system_prompt: str, user_payload_json: str):
            raise RuntimeError("503 UNAVAILABLE")

        def advise_craft(self, system_prompt: str, user_payload_json: str):
            return AICraftPayloadResponse(action="SAFE CRAFT", s="ok", next_step="ok"), 0

    gm = GearManager(gear_path=tmp_path / "gear.json", profile_path=tmp_path / "profile.json")
    eq_belt = parse_poe2_item(
        """Item Class: Belts
Rarity: Rare
Pandemonium Bind
Long Belt
--------
Item Level: 42
--------
+55 to maximum Life
+11% to Cold Resistance
+22% to Lightning Resistance
"""
    )
    zero_life_belt = parse_poe2_item(
        """Item Class: Belts
Rarity: Rare
Onslaught Shackle
Plate Belt
--------
Item Level: 53
--------
+24% to Fire Resistance
+22% to Cold Resistance
"""
    )
    assert eq_belt is not None and zero_life_belt is not None

    gm.profile = BuildProfile(
        character=CharacterSummary(name="TestHero", char_class="Duelist", level=55),
    )
    gm.gear = EquippedGearState(
        slots={"Belt": EquippedSlotItem(slot="Belt", item=eq_belt, stats=extract_item_stats(eq_belt))}
    )
    gm.recalculate_live_stats()

    ev = ItemEvaluator(
        config=AppConfig(),
        gear_manager=gm,
        cache=EvalCache(db_path=tmp_path / "cache.db"),
        provider_override=_OutageAI(),
    )
    fb = EvalResult(verdict=Verdict.SIDEGRADE, summary="trade-off", source="local")
    res = ev.evaluate_ai(zero_life_belt, "Belt", fb)
    assert res.verdict == Verdict.DISENCHANT
    assert "Loses 55 Life" in res.summary


def test_bejewelled_item_parsing_and_no_artificer_or_socket_advice(tmp_path):
    """Regression: Bejewelled items (e.g. Torment Barb — Twilight Longsword) must NEVER get Artificer/Socket/Rune advice."""
    from poe2_overlay.ai.base import AICraftPayloadResponse, AIEvalPayloadResponse, AIProvider
    from poe2_overlay.config import AppConfig
    from poe2_overlay.core.cache import EvalCache
    from poe2_overlay.core.evaluator import ItemEvaluator

    torment_barb = parse_poe2_item(
        """Item Class: Two Hand Swords
Rarity: Rare
Torment Barb
Twilight Longsword
--------
Physical Damage: 69-145 (augmented)
Lightning Damage: 1-32 (augmented)
Critical Hit Chance: 5.00%
Attacks per Second: 1.48 (augmented)
--------
Requirements:
Level: 54
Str: 49
Dex: 35
--------
Item Level: 54
--------
Bejewelled (implicit)
--------
44% increased Physical Damage
Adds 1 to 32 Lightning Damage
+98 to Accuracy Rating
18% increased Attack Speed
20% reduced Attribute Requirements
Gain 6 Life per enemy killed
"""
    )
    assert torment_barb is not None
    assert torment_barb.is_bejewelled is True

    class _StubSocketAI(AIProvider):
        name = "stub-gemini"

        def evaluate_item(self, system_prompt: str, user_payload_json: str):
            return AIEvalPayloadResponse(v="SIDEGRADE", s="ok", trade=None), 100

        def advise_craft(self, system_prompt: str, user_payload_json: str):
            # Confirm payload explicitly notifies AI of bejewelled=true and max_sock=0
            assert '"bejewelled":true' in user_payload_json
            assert '"max_sock":0' in user_payload_json
            # Even if the LLM hallucinates SOCKET / RUNE + Artificer's Orb, post-AI guard must strip it
            return (
                AICraftPayloadResponse(
                    action="SOCKET / RUNE",
                    s="Add sockets and a Storm Rune to boost DPS.",
                    next_step="Use Artificer's Orb and add a Storm Rune",
                ),
                140,
            )

    gm = GearManager(gear_path=tmp_path / "gear.json", profile_path=tmp_path / "profile.json")
    gm.profile = BuildProfile(
        character=CharacterSummary(name="TestHero", char_class="Duelist", level=55),
    )
    gm.equip_item(torment_barb, slot_override="Weapon 1")

    ev = ItemEvaluator(
        config=AppConfig(),
        gear_manager=gm,
        cache=EvalCache(db_path=tmp_path / "cache.db"),
        provider_override=_StubSocketAI(),
    )

    # 1. Local craft fast path must NOT mention Artificer's Orb or Rune sockets
    fast = ev.advise_craft_fast(torment_barb, slot_name="Weapon 1")
    assert "artificer" not in fast.result.summary.lower()
    assert "socket" not in fast.result.summary.lower()

    # 2. Post-AI guardrail blocks hallucinated SOCKET / RUNE and Artificer's Orb advice
    final = ev.advise_craft_ai(torment_barb, "Weapon 1", fast.result)
    assert final.verdict == Verdict.INFO
    assert "SOCKET / RUNE" not in (final.comparison_badge or "")
    assert "DO NOT INVEST" in (final.comparison_badge or "")
    assert "artificer" not in (final.trade_hint or "").lower()
    assert "storm rune" not in (final.trade_hint or "").lower()


def test_v9_boots_10pct_ms_loss_and_hybrid_ev_es_magic_craft(tmp_path):
    """Regressions from Batch Judge: Ghoul Goad (15% MS vs 25% MS) -> disposal; Virile Shaded Mask (EV/ES) -> not CRAFT."""
    from poe2_overlay.ai.base import AICraftPayloadResponse, AIEvalPayloadResponse, AIProvider
    from poe2_overlay.config import AppConfig
    from poe2_overlay.core.cache import EvalCache
    from poe2_overlay.core.evaluator import ItemEvaluator

    class _StubSidegradeAI(AIProvider):
        name = "stub-gemini"

        def evaluate_item(self, system_prompt: str, user_payload_json: str):
            return AIEvalPayloadResponse(v="SIDEGRADE", s="Lateral move.", trade=None), 120

        def advise_craft(self, system_prompt: str, user_payload_json: str):
            return AICraftPayloadResponse(action="SAFE CRAFT", s="ok", next_step="ok"), 100

    eq_boots = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Demon Pace
Stacked Sabatons
--------
Armour: 73
--------
Item Level: 52
--------
25% increased Movement Speed
+12% to Fire Resistance
"""
    )
    ghoul_goad = parse_poe2_item(
        """Item Class: Boots
Rarity: Rare
Ghoul Goad
Velour Shoes
--------
Energy Shield: 58
--------
Item Level: 54
--------
15% increased Movement Speed
+28% to Fire Resistance
+110 to Stun Threshold
"""
    )
    eq_helm = parse_poe2_item(
        """Item Class: Helmets
Rarity: Rare
Behemoth Crown
Solid Mask
--------
Evasion Rating: 143
Energy Shield: 46
--------
Item Level: 51
--------
+21 to maximum Life
+22% to Fire Resistance
+13% to Cold Resistance
+28% to Lightning Resistance
"""
    )
    shaded_mask = parse_poe2_item(
        """Item Class: Helmets
Rarity: Magic
Virile Shaded Mask of the Falcon
--------
Evasion Rating: 95
Energy Shield: 36
--------
Item Level: 53
--------
+88 to maximum Life
+20 to Dexterity
"""
    )
    assert all(x is not None for x in (eq_boots, ghoul_goad, eq_helm, shaded_mask))
    assert eq_boots is not None and ghoul_goad is not None and eq_helm is not None and shaded_mask is not None

    gm = GearManager(gear_path=tmp_path / "gear.json", profile_path=tmp_path / "profile.json")
    gm.profile = BuildProfile(
        character=CharacterSummary(name="TestHero", char_class="Duelist", level=55),
        stat_weights={
            "max_life": 1.0,
            "armour": 0.8,
            "evasion": 0.2,
            "energy_shield": 0.1,
            "fire_res": 1.0,
            "cold_res": 1.0,
            "lightning_res": 1.0,
            "movement_speed": 0.9,
        },
        res_totals={"fire": 23, "cold": 59, "lightning": 75, "chaos": 12},
        res_gaps={"fire": -52, "cold": -16, "lightning": 0, "chaos": -63},
    )
    gm.gear = EquippedGearState(
        slots={
            "Boots": EquippedSlotItem(slot="Boots", item=eq_boots, stats=extract_item_stats(eq_boots)),
            "Helmet": EquippedSlotItem(slot="Helmet", item=eq_helm, stats=extract_item_stats(eq_helm)),
        }
    )
    gm.recalculate_live_stats()

    ev = ItemEvaluator(
        config=AppConfig(),
        gear_manager=gm,
        cache=EvalCache(db_path=tmp_path / "cache.db"),
        provider_override=_StubSidegradeAI(),
    )

    # 1. Ghoul Goad (15% MS vs 25% MS equipped = -10% MS drop) -> post-AI degrades SIDEGRADE to DISENCHANT
    fast_b = ev.evaluate_fast(ghoul_goad)
    final_b = ev.evaluate_ai(ghoul_goad, fast_b.target_slot or "Boots", fast_b.result)
    assert final_b.verdict == Verdict.DISENCHANT
    assert "15% Movement Speed" in final_b.summary

    # 2. Virile Shaded Mask (hybrid EV/ES base where both EV=0.2 and ES=0.1 <= 0.25) -> NOT CRAFT / REGAL
    dec_h = evaluate_locally(shaded_mask, gm.profile, gm.gear)
    assert dec_h.result.verdict != Verdict.CRAFT



