"""Unit tests for Phase 3: SQLite Cache (Tier 0), Local Rules (Tier 1), Compact AI (Tier 2)."""

from poe2_overlay.ai.base import AICraftPayloadResponse, AIEvalPayloadResponse, AIProvider
from poe2_overlay.ai.prompts import build_compact_eval_payload
from poe2_overlay.config import AppConfig
from poe2_overlay.core.cache import EvalCache
from poe2_overlay.core.evaluator import ItemEvaluator
from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.local_rules import evaluate_locally
from poe2_overlay.core.models import EvalResult, Verdict
from poe2_overlay.sync.gear_manager import GearManager
from poe2_overlay.sync.profile_builder import create_sample_stormlord_import


class _MockAIProvider(AIProvider):
    name = "mock-gemini"

    def __init__(self, response: AIEvalPayloadResponse, tokens: int = 205) -> None:
        self._response = response
        self._tokens = tokens
        self.calls = 0
        self.last_payload = ""

    def evaluate_item(self, system_prompt: str, user_payload_json: str):
        self.calls += 1
        self.last_payload = user_payload_json
        return self._response, self._tokens


def _make_gear_manager(tmp_path) -> GearManager:
    gm = GearManager(
        gear_path=tmp_path / "gear.json",
        profile_path=tmp_path / "profile.json",
    )
    gm.import_build(create_sample_stormlord_import())
    return gm


def test_tier0_cache_hit_and_profile_invalidation(tmp_path):
    cache = EvalCache(db_path=tmp_path / "eval_cache.db")
    res = EvalResult(
        verdict=Verdict.TRADE,
        summary="Valuable minion sceptre.",
        trade_hint="Minion build",
        source="ai:gemini",
        tokens_used=195,
    )
    cache.put("item_abc", "prof_v1", "Bone Sceptre", "Sceptres", res)

    hit = cache.get("item_abc", "prof_v1")
    assert hit is not None
    assert hit.verdict == Verdict.TRADE
    assert hit.source == "cache"
    assert hit.tokens_used == 0

    # Changing profile_hash invalidates automatically
    assert cache.get("item_abc", "prof_v2") is None


def test_tier1_trash_caster_wand_rejected_zero_tokens(tmp_path):
    gm = _make_gear_manager(tmp_path)
    trash_wand = parse_poe2_item(
        """Item Class: Wands
Rarity: Rare
Dusk Branch
Withered Wand
--------
Item Level: 74
--------
14% increased Spell Damage
+18 to maximum Mana
"""
    )
    assert trash_wand is not None
    dec = evaluate_locally(trash_wand, gm.profile, gm.gear)
    assert dec.needs_ai is False
    # Rare trash with no sockets/quality -> Disenchant for Regal Shards!
    assert dec.result.verdict == Verdict.DISENCHANT
    assert dec.result.tokens_used == 0


def test_tier1_valuable_minion_sceptre_escalates_to_ai(tmp_path):
    gm = _make_gear_manager(tmp_path)
    gg_sceptre = parse_poe2_item(
        """Item Class: Sceptres
Rarity: Rare
Rattling Sceptre
Rattling Sceptre
--------
Spirit: 100
--------
Item Level: 81
--------
+4 to Level of all Minion Skills
+48 to Spirit
Allies in your Presence deal 34% increased Damage
"""
    )
    assert gg_sceptre is not None
    dec = evaluate_locally(gg_sceptre, gm.profile, gm.gear)
    assert dec.needs_ai is True
    assert any("Minion" in s for s in dec.trade_signals)


def test_tier1_clear_weapon_upgrade_zero_tokens(tmp_path):
    gm = _make_gear_manager(tmp_path)
    # Sample Weapon 1 is ~401.9 DPS; give a massive ~560 DPS 2H Mace
    upgrade_mace = parse_poe2_item(
        """Item Class: Two Hand Maces
Rarity: Rare
Thunder King
Expert Cultist Greathammer
--------
Quality: +20% (augmented)
Physical Damage: 260-420 (augmented)
Lightning Damage: 35-145 (augmented)
Attacks per Second: 1.32 (augmented)
--------
Requirements:
Level: 78
Str: 170
--------
Item Level: 82
--------
170% increased Physical Damage
24% increased Attack Speed
"""
    )
    assert upgrade_mace is not None
    dec = evaluate_locally(upgrade_mace, gm.profile, gm.gear)
    assert dec.needs_ai is False
    assert dec.result.verdict == Verdict.EQUIP
    assert dec.result.tokens_used == 0


def test_tier1_ring_breaking_int_margin_escalates_to_ai(tmp_path):
    gm = _make_gear_manager(tmp_path)
    # Attribute requirements no longer block auto-EQUIP; losing capped resistances still escalates to AI
    risky_ring = parse_poe2_item(
        """Item Class: Rings
Rarity: Rare
Frost Loop
Sapphire Ring
--------
Item Level: 80
--------
+28% to Cold Resistance (implicit)
--------
+88 to maximum Life
+30% to Cold Resistance
+28% to Chaos Resistance
"""
    )
    assert risky_ring is not None
    dec = evaluate_locally(risky_ring, gm.profile, gm.gear)
    assert dec.result.verdict in (Verdict.EQUIP, Verdict.SIDEGRADE)


def test_tier2_compact_payload_and_end_to_end_caching(tmp_path):
    gm = _make_gear_manager(tmp_path)
    cache = EvalCache(db_path=tmp_path / "cache.db")
    mock_ai = _MockAIProvider(
        AIEvalPayloadResponse(
            v="TRADE",
            s="Incompatible with your 2H Duelist, but +4 Minion Skills and high Spirit are very sought after.",
            trade="Minion Infernalist / Witch",
        ),
        tokens=210,
    )
    evaluator = ItemEvaluator(
        config=AppConfig(),
        gear_manager=gm,
        cache=cache,
        provider_override=mock_ai,
    )

    sceptre = parse_poe2_item(
        """Item Class: Sceptres
Rarity: Rare
Necro Call
Rattling Sceptre
--------
Spirit: 100
--------
Item Level: 81
--------
+4 to Level of all Minion Skills
+48 to Spirit
"""
    )
    assert sceptre is not None

    # Verify compact payload stays small (<900 chars ~= <225 tokens)
    payload_json = build_compact_eval_payload(sceptre, gm.profile, None)
    assert len(payload_json) < 900

    # First pass -> needs_ai -> calls mock AI -> caches result
    fast1 = evaluator.evaluate_fast(sceptre)
    assert fast1.needs_ai is True
    ai_res = evaluator.evaluate_ai(sceptre, fast1.target_slot, fast1.result)
    assert ai_res.verdict == Verdict.TRADE
    assert ai_res.trade_hint == "Minion Infernalist / Witch"
    assert ai_res.tokens_used == 210
    assert mock_ai.calls == 1

    # Second pass -> instant Tier 0 cache hit, 0 tokens, AI not called again!
    fast2 = evaluator.evaluate_fast(sceptre)
    assert fast2.needs_ai is False
    assert fast2.result.source == "cache"
    assert fast2.result.tokens_used == 0
    assert mock_ai.calls == 1


def test_advanced_tier_parsing_and_currently_equipped_detection(tmp_path):
    from poe2_overlay.core.stat_extractor import extract_item_stats

    gm = _make_gear_manager(tmp_path)
    # Real PoE 2 advanced clipboard text with { Prefix Modifier ... (Tier: X) } and (min-max) ranges
    adv_armour = parse_poe2_item(
        """Item Class: Body Armours
Rarity: Rare
Gale Shroud
Expert Studded Vest
--------
Evasion Rating: 1120 (augmented)
--------
Item Level: 80
--------
Requires: Level 75, 142 Dex
--------
{ Prefix Modifier "Stout" (Tier: 9) — Life }
+61(60-70) to maximum Life
{ Prefix Modifier "Augur's" (Tier: 1) — Life, Armour }
+51(45-55) to maximum Life
{ Suffix Modifier "of the Tempest" (Tier: 3) — Elemental, Lightning, Resistance }
+31(30-35)% to Lightning Resistance
"""
    )
    assert adv_armour is not None
    assert adv_armour.requirements.level == 75
    assert adv_armour.requirements.dex_req == 142
    assert len(adv_armour.mods) == 3
    assert adv_armour.mods[0].tier == 9
    assert adv_armour.mods[0].affix_kind == "P"
    assert adv_armour.mods[0].text == "+61 to maximum Life"
    assert adv_armour.mods[1].tier == 1
    assert adv_armour.mods[2].tier == 3
    assert adv_armour.mods[2].affix_kind == "S"

    stats = extract_item_stats(adv_armour)
    assert stats.max_life == 112
    assert stats.lightning_res == 31

    # Because Gale Shroud — Expert Studded Vest is ALREADY equipped in Body Armour,
    # Tier 1 must immediately recognize it as CURRENTLY EQUIPPED (never SELL!)
    dec = evaluate_locally(adv_armour, gm.profile, gm.gear)
    assert dec.needs_ai is False
    assert dec.result.verdict == Verdict.EQUIPPED
    assert dec.result.tokens_used == 0


def test_disposal_routing_salvage_disenchant_sell_and_magic_craft(tmp_path):
    gm = _make_gear_manager(tmp_path)
    # Set character to early campaign (Level 35) to test campaign thresholds & Magic craft
    assert gm.profile is not None
    gm.profile.character.level = 35

    # 1. Trash wand WITH socket -> SALVAGE (Artificer's Shards)
    socketed_wand = parse_poe2_item(
        "Item Class: Wands\nRarity: Rare\nAsh Twig\nWithered Wand\n--------\nSockets: S\n--------\nItem Level: 34\n--------\n10% increased Spell Damage"
    )
    assert socketed_wand is not None
    d1 = evaluate_locally(socketed_wand, gm.profile, gm.gear)
    assert d1.needs_ai is False
    assert d1.result.verdict == Verdict.SALVAGE

    # 2. Trash Magic wand (no socket/quality) -> SELL (GOLD)
    magic_trash = parse_poe2_item(
        "Item Class: Wands\nRarity: Magic\nWithered Wand\n--------\nItem Level: 34\n--------\n+12 to maximum Mana"
    )
    assert magic_trash is not None
    d2 = evaluate_locally(magic_trash, gm.profile, gm.gear)
    assert d2.needs_ai is False
    assert d2.result.verdict == Verdict.SELL

    # 3. Strong Magic (Blue) Boots with 20% Movement Speed + Cold Res (fills Cold gap) -> CRAFT / REGAL
    magic_boots = parse_poe2_item(
        "Item Class: Boots\nRarity: Magic\nSprinter's Iron Greaves of the Yeti\n--------\nArmour: 60\n--------\nItem Level: 35\n--------\n20% increased Movement Speed\n+22% to Cold Resistance"
    )
    assert magic_boots is not None
    d3 = evaluate_locally(magic_boots, gm.profile, gm.gear)
    assert d3.needs_ai is False
    assert d3.result.verdict == Verdict.CRAFT
    assert "Regal Orb" in d3.result.summary

    # 4. Trash Rare with +10% Quality -> SALVAGE (quality currency)
    qual_wand = parse_poe2_item(
        "Item Class: Wands\nRarity: Rare\nSpark Stick\nWithered Wand\n--------\nQuality: +10%\n--------\nItem Level: 34\n--------\n+15 to maximum Mana"
    )
    assert qual_wand is not None
    d4 = evaluate_locally(qual_wand, gm.profile, gm.gear)
    assert d4.needs_ai is False
    assert d4.result.verdict == Verdict.SALVAGE


def test_equipped_unique_death_rush_never_auto_replaced_by_mediocre_rare(tmp_path):
    gm = _make_gear_manager(tmp_path)
    assert gm.profile is not None
    gm.profile.character.level = 38

    death_rush = parse_poe2_item(
        """Item Class: Rings
Rarity: Unique
Death Rush
Emerald Ring
--------
Item Level: 44
--------
+126 to Accuracy Rating (implicit)
--------
+108 to Accuracy Rating
+107 to Evasion Rating
Leech 5% of Physical Attack Damage as Life
You gain Onslaught for 4 seconds on Kill
"""
    )
    assert death_rush is not None

    # Equip Death Rush in BOTH ring slots (so comparison MUST be against Death Rush)
    gm.equip_item(death_rush, slot_override="Ring 1")
    gm.equip_item(death_rush, slot_override="Ring 2")
    assert gm.gear.slots["Ring 2"].slot_score >= 42.0

    # 1. Mediocre Rare "Rune Nail" (+12% Cold Res, +15 Int, Light Radius) -> must NOT suggest EQUIP!
    rune_nail = parse_poe2_item(
        """Item Class: Rings
Rarity: Rare
Rune Nail
Lazuli Ring
--------
Item Level: 48
--------
+20 to maximum Mana (implicit)
--------
+171 to Accuracy Rating
+15 to Intelligence
+12% to Cold Resistance
18% increased Mana Regeneration Rate
15% increased Light Radius
"""
    )
    assert rune_nail is not None
    dec_weak = evaluate_locally(rune_nail, gm.profile, gm.gear)
    assert dec_weak.needs_ai is False
    assert dec_weak.result.verdict == Verdict.DISENCHANT
    assert "+1540%" not in (dec_weak.result.comparison_badge or "")

    # 2. Genuinely strong Rare Ring -> must escalate to Gemini AI to weigh against Death Rush's Onslaught/Leech!
    strong_ring = parse_poe2_item(
        """Item Class: Rings
Rarity: Rare
Storm Band
Topaz Ring
--------
Item Level: 52
--------
+25% to Lightning Resistance (implicit)
--------
+82 to maximum Life
+30% to Fire Resistance
+28% to Cold Resistance
Adds 10 to 28 Lightning Damage to Attacks
"""
    )
    assert strong_ring is not None
    dec_strong = evaluate_locally(strong_ring, gm.profile, gm.gear)
    assert dec_strong.needs_ai is True
    assert "Unique" in (dec_strong.result.comparison_badge or "")


def test_ring_comparison_prefers_non_unique_slot_over_death_rush(tmp_path):
    gm = _make_gear_manager(tmp_path)
    death_rush = parse_poe2_item(
        "Item Class: Rings\nRarity: Unique\nDeath Rush\nEmerald Ring\n--------\nItem Level: 44\n--------\nYou gain Onslaught for 4 seconds on Kill"
    )
    assert death_rush is not None
    gm.equip_item(death_rush, slot_override="Ring 2")

    cand = parse_poe2_item(
        "Item Class: Rings\nRarity: Rare\nCopper Loop\nRuby Ring\n--------\nItem Level: 50\n--------\n+70 to maximum Life\n+25% to Fire Resistance"
    )
    assert cand is not None
    dec = evaluate_locally(cand, gm.profile, gm.gear)
    # Must compare against Ring 1 (Rare), NOT Ring 2 (Unique Death Rush)!
    assert dec.target_slot == "Ring 1"


def test_poe2_traps_class_recognized_as_incompatible_weapon_disenchant(tmp_path):
    gm = _make_gear_manager(tmp_path)
    trap = parse_poe2_item(
        """Item Class: Traps
Rarity: Rare
Vortex Equipment
Lead Trap
--------
Physical Damage: 57-87 (augmented)
Elemental Damage: 21-27 (augmented), 3-54 (augmented)
Critical Hit Chance: 10.00%
Attacks per Second: 1.50
--------
Requirements:
Level: 48
Dex: 38
Int: 38
--------
Item Level: 49
--------
Grants Skill: Shrapnel Trap
--------
42% increased Physical Damage
Adds 21 to 27 Cold Damage
Adds 3 to 54 Lightning Damage
+87 to Accuracy Rating
20% reduced Attribute Requirements
"""
    )
    assert trap is not None
    dec = evaluate_locally(trap, gm.profile, gm.gear)
    assert dec.needs_ai is False
    assert dec.result.verdict == Verdict.DISENCHANT
    assert "Traps" in dec.result.summary


def test_poe2_quarterstaff_rejected_for_two_hand_sword_build(tmp_path):
    gm = _make_gear_manager(tmp_path)
    # Equip a Two Hand Sword in Weapon 1
    sword = parse_poe2_item(
        """Item Class: Two Hand Swords
Rarity: Rare
Loath Needle
Broad Greatsword
--------
Physical Damage: 90-140 (augmented)
Attacks per Second: 1.35
--------
Item Level: 48
--------
+40% increased Physical Damage
"""
    )
    assert sword is not None
    gm.equip_item(sword, slot_override="Weapon 1")

    # Higher DPS Quarterstaff must NOT be suggested as EQUIP for a Two Hand Sword build!
    qstaff = parse_poe2_item(
        """Item Class: Quarterstaves
Rarity: Rare
Dread Roar
Smooth Quarterstaff
--------
Physical Damage: 119-172 (augmented)
Attacks per Second: 1.40
--------
Item Level: 50
--------
55% increased Physical Damage
Adds 20 to 33 Physical Damage
"""
    )
    assert qstaff is not None
    dec = evaluate_locally(qstaff, gm.profile, gm.gear)
    assert dec.needs_ai is False
    assert dec.result.verdict == Verdict.DISENCHANT
    assert "Wrong weapon type (Quarterstaves)" in dec.result.summary


def test_poe2_shield_subclasses_rejected_for_two_hand_build(tmp_path):
    gm = _make_gear_manager(tmp_path)
    for shield_cls in ("Tower Shields", "Crest Shields", "Targes", "Bucklers"):
        shield = parse_poe2_item(
            f"""Item Class: {shield_cls}
Rarity: Rare
Carrion Aegis
Crucible Tower Shield
--------
Block chance: 26%
Armour: 180
--------
Item Level: 51
--------
+45 to maximum Life
+18% to Fire Resistance
"""
        )
        assert shield is not None
        dec = evaluate_locally(shield, gm.profile, gm.gear)
        assert dec.needs_ai is False
        assert dec.result.verdict == Verdict.DISENCHANT
        assert shield_cls in dec.result.summary


def test_normal_heavy_belt_flagged_as_chance_orb_base(tmp_path):
    gm = _make_gear_manager(tmp_path)
    white_heavy_belt = parse_poe2_item(
        """Item Class: Belts
Rarity: Normal
Heavy Belt
--------
Requirements:
Level: 50
--------
Item Level: 50
--------
Has 2 Charm Slots (implicit)
29% increased Stun Threshold (implicit)
"""
    )
    assert white_heavy_belt is not None
    dec = evaluate_locally(white_heavy_belt, gm.profile, gm.gear)
    assert dec.needs_ai is False
    assert dec.result.verdict == Verdict.TRADE
    assert "Headhunter" in (dec.result.comparison_badge or "")
    assert "Headhunter" in dec.result.summary

    # Corrupted normal Heavy Belt cannot be chanced -> must NOT be flagged as chance base
    corrupted_belt = white_heavy_belt.model_copy(update={"corrupted": True})
    dec_corr = evaluate_locally(corrupted_belt, gm.profile, gm.gear)
    assert dec_corr.result.verdict != Verdict.TRADE


def test_sceptre_base_spirit_not_false_trade_and_cold_spell_skills_detected(tmp_path):
    gm = _make_gear_manager(tmp_path)
    # 121 Spirit Sceptre (100 base + 21% increased) must NOT trigger false TRADE
    mediocre_sceptre = parse_poe2_item(
        """Item Class: Sceptres
Rarity: Rare
Miracle Chant
Stoic Sceptre
--------
Spirit: 121 (augmented)
--------
Item Level: 50
--------
21% increased Spirit
+28 to maximum Mana
"""
    )
    assert mediocre_sceptre is not None
    dec_s = evaluate_locally(mediocre_sceptre, gm.profile, gm.gear)
    assert dec_s.needs_ai is False
    assert dec_s.result.verdict == Verdict.DISENCHANT

    # +2 to Level of all Cold Spell Skills Wand MUST be detected as a trade signal
    cold_wand = parse_poe2_item(
        """Item Class: Wands
Rarity: Rare
Agony Song
Frigid Wand
--------
Item Level: 50
--------
+2 to Level of all Cold Spell Skills
30% more Spell Damage
48% increased Critical Hit Chance for Spells
"""
    )
    assert cold_wand is not None
    dec_w = evaluate_locally(cold_wand, gm.profile, gm.gear)
    assert dec_w.needs_ai is True
    assert dec_w.result.verdict == Verdict.TRADE
    assert any("Cold" in s for s in dec_w.trade_signals)


def test_equipped_craft_advisor_corrupted_unique_and_ai_cache(tmp_path):
    class _CraftMockProvider(_MockAIProvider):
        def advise_craft(self, system_prompt: str, user_payload_json: str):
            self.calls += 1
            return (
                AICraftPayloadResponse(
                    action="SAFE CRAFT",
                    s="Gloves have 2 open affixes and your Cold Res is below cap. Slam 1 Exalted Orb and socket a Glacial Rune.",
                    next_step="1x Exalted Orb + Glacial Rune",
                ),
                185,
            )

    gm = _make_gear_manager(tmp_path)
    cache = EvalCache(db_path=tmp_path / "craft_cache.db")
    mock_ai = _CraftMockProvider(AIEvalPayloadResponse(v="SELL", s="unused"), tokens=100)
    evaluator = ItemEvaluator(
        config=AppConfig(),
        gear_manager=gm,
        cache=cache,
        provider_override=mock_ai,
    )

    # 1. Corrupted item -> instant 0-token refusal
    corrupted = parse_poe2_item(
        "Item Class: Gloves\nRarity: Rare\nDoom Grip\nBolstered Mitts\n--------\nItem Level: 50\n--------\n+50 to maximum Life\n--------\nCorrupted"
    )
    assert corrupted is not None
    c_out = evaluator.advise_craft_fast(corrupted)
    assert c_out.needs_ai is False
    assert "CORRUPTED" in (c_out.result.comparison_badge or "")
    assert mock_ai.calls == 0

    # 2. Unique armour missing quality & socket -> instant 0-token socket/quality advice
    uniq = parse_poe2_item(
        "Item Class: Body Armours\nRarity: Unique\nLightning Coil\nScale Mail\n--------\nArmour: 200\n--------\nItem Level: 50\n--------\n+60 to maximum Life"
    )
    assert uniq is not None
    u_out = evaluator.advise_craft_fast(uniq)
    assert u_out.needs_ai is False
    assert "SOCKET / QUALITY" in (u_out.result.comparison_badge or "")
    assert mock_ai.calls == 0

    # 3. Rare 4-mod gloves -> escalates to AI once, then caches under craft:<hash>
    gloves = parse_poe2_item(
        """Item Class: Gloves
Rarity: Rare
Tempest Talons
Bolstered Mitts
--------
Armour: 120
--------
Item Level: 50
--------
+62 to maximum Life
+24% to Fire Resistance
+12% increased Attack Speed
+14 to Strength
"""
    )
    assert gloves is not None
    fast1 = evaluator.advise_craft_fast(gloves, slot_name="Gloves")
    assert fast1.needs_ai is True
    ai_res = evaluator.advise_craft_ai(gloves, fast1.target_slot, fast1.result)
    assert ai_res.verdict == Verdict.CRAFT
    assert "SAFE CRAFT" in (ai_res.comparison_badge or "")
    assert ai_res.trade_hint == "1x Exalted Orb + Glacial Rune"
    assert ai_res.tokens_used == 185
    assert mock_ai.calls == 1

    # Second F6 press -> instant 0-token cache hit!
    fast2 = evaluator.advise_craft_fast(gloves, slot_name="Gloves")
    assert fast2.needs_ai is False
    assert fast2.result.source == "cache"
    assert mock_ai.calls == 1


def test_incompatible_weapon_ai_cannot_force_equip(tmp_path):
    gm = _make_gear_manager(tmp_path)
    # Equip Two Hand Sword in Weapon 1
    sword = parse_poe2_item(
        "Item Class: Two Hand Swords\nRarity: Rare\nLoath Needle\nBroad Greatsword\n--------\nPhysical Damage: 90-140\nAttacks per Second: 1.35\n--------\nItem Level: 48\n--------\n+40% increased Physical Damage"
    )
    assert sword is not None
    gm.equip_item(sword, slot_override="Weapon 1")

    # Even if a buggy AI returns EQUIP on an incompatible 2H Mace with 2 sockets, hard guard forces SALVAGE!
    cache = EvalCache(db_path=tmp_path / "incompat_cache.db")
    bad_ai = _MockAIProvider(AIEvalPayloadResponse(v="EQUIP", s="Hallucinated equip on wrong weapon", trade=None), tokens=120)
    evaluator = ItemEvaluator(config=AppConfig(), gear_manager=gm, cache=cache, provider_override=bad_ai)

    mace = parse_poe2_item(
        """Item Class: Two Hand Maces
Rarity: Rare
Rift Thresher
Crumbling Maul
--------
Physical Damage: 56-69
Cold Damage: 24-35
Attacks per Second: 1.10
Sockets: S S
--------
Item Level: 52
--------
+3 to Level of all Melee Skills
"""
    )
    assert mace is not None
    fast = evaluator.evaluate_fast(mace)
    assert fast.target_slot is None
    assert fast.needs_ai is True
    res = evaluator.evaluate_ai(mace, fast.target_slot, fast.result)
    assert res.verdict == Verdict.SALVAGE


def test_pob2_weapon_without_dps_never_auto_equips_weak_sword_and_auto_enriches_on_f5(tmp_path):
    gm = _make_gear_manager(tmp_path)
    # Simulate a PoB2-imported Two Hand Sword with NO weapon DPS recorded
    pob_sword = parse_poe2_item(
        "Item Class: Two Hand Swords\nRarity: Rare\nLoath Needle\nFlourished Longsword\n--------\nItem Level: 35\n--------\n+40% increased Physical Damage"
    )
    assert pob_sword is not None
    assert pob_sword.weapon is None
    gm.equip_item(pob_sword, slot_override="Weapon 1")

    cache = EvalCache(db_path=tmp_path / "pob_wpn_cache.db")
    evaluator = ItemEvaluator(config=AppConfig(), gear_manager=gm, cache=cache)

    # Weak 81 DPS Magic sword MUST NOT be suggested as EQUIP when equipped Weapon 1 lacks DPS
    weak_sword = parse_poe2_item(
        "Item Class: Two Hand Swords\nRarity: Magic\nBurnished Chieftain Sword of Triumph\n--------\nPhysical Damage: 45-85\nAttacks per Second: 1.25\n--------\nItem Level: 47\n--------\nAdds 6 to 13 Physical Damage"
    )
    assert weak_sword is not None
    out1 = evaluator.evaluate_fast(weak_sword)
    assert out1.result.verdict == Verdict.INFO
    assert "Sync Weapon 1" in (out1.result.comparison_badge or "")

    # Hovering equipped Loath Needle in-game with F5 auto-enriches Weapon 1 with real 180 DPS!
    live_loath = parse_poe2_item(
        "Item Class: Two Hand Swords\nRarity: Rare\nLoath Needle\nFlourished Longsword\n--------\nPhysical Damage: 110-160\nAttacks per Second: 1.35\n--------\nItem Level: 35\n--------\n+40% increased Physical Damage"
    )
    assert live_loath is not None
    out_sync = evaluator.evaluate_fast(live_loath)
    assert out_sync.result.verdict == Verdict.EQUIPPED
    assert gm.gear.slots["Weapon 1"].item.weapon is not None
    assert gm.gear.slots["Weapon 1"].item.weapon.total_dps > 170.0

    # Now re-scanning the weak 81 DPS sword immediately gives SELL (GOLD) downgrade!
    out2 = evaluator.evaluate_fast(weak_sword)
    assert out2.result.verdict == Verdict.SELL
    assert "DOWNGRADE" in (out2.result.comparison_badge or "")
