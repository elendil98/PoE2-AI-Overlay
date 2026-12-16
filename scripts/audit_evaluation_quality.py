"""Adversarial Domain Evaluation Stress-Test for PoE2 AI-Overlay.

Loads the user's active character profile from data/config.json + data/profiles/<active>/
and runs ~900+ targeted synthetic PoE 2 items (backed by real PoB2 base types when cached)
across 4 adversarial scenarios:
  - Scenario A: False Negatives (strong real upgrades erroneously discarded to SALVAGE/DISENCHANT/SELL)
  - Scenario B: False Positives (trap / junk items erroneously promoted to EQUIP)
  - Scenario C: Equipment & Build Constraints (unmet level/attr reqs, incompatible classes/offhands)
  - Scenario D: Borderline & AI Escalation Calibration (should escalate vs shouldn't, prompt inspection)

Run offline (0 tokens, deterministic):
    .\\.venv\\Scripts\\python.exe scripts\\audit_evaluation_quality.py
"""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from poe2_overlay.ai.prompts import build_compact_eval_payload
from poe2_overlay.config import AppConfig
from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.local_rules import (
    LocalDecision,
    _effective_weapon_dps,
    evaluate_locally,
    score_non_weapon_item,
)
from poe2_overlay.core.models import BuildProfile, EquippedGearState, ParsedItem, Verdict
from poe2_overlay.sync.gear_manager import GearManager

DISPOSAL_VERDICTS = {Verdict.SALVAGE, Verdict.DISENCHANT, Verdict.SELL}
KEEP_OR_UPGRADE_VERDICTS = {Verdict.EQUIP, Verdict.SIDEGRADE, Verdict.CRAFT, Verdict.TRADE}

SEED = 20261215


@dataclass
class AuditCase:
    case_id: str
    scenario: str  # A, B, C, D
    subcase: str
    category: str  # Weapon 2H, Weapon 1H/Caster, Armour, Jewellery, Flask/Charm
    expected_desc: str
    raw_text: str
    is_failure: Callable[[LocalDecision], bool]
    notes: str = ""


@dataclass
class FailureRecord:
    case: AuditCase
    item: ParsedItem
    decision: LocalDecision
    cand_score: float
    eq_score: float
    eq_label: str
    ai_payload_preview: Optional[str] = None


def _load_pob2_bases() -> dict[str, list[dict]]:
    cache_path = Path("data/fuzz_corpus_cache.json")
    if not cache_path.exists():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        by_cls: dict[str, list[dict]] = defaultdict(list)
        for b in data.get("bases", []):
            by_cls[b.get("item_class", "")].append(b)
        return by_cls
    except Exception:
        return {}


def _pick_base(bases_by_cls: dict[str, list[dict]], item_class: str, fallback: str, rng: random.Random) -> str:
    pool = bases_by_cls.get(item_class, [])
    if not pool:
        return fallback
    return str(rng.choice(pool).get("name", fallback))


def _make_weapon_text(
    item_class: str,
    name: str,
    base_type: str,
    rarity: str = "Rare",
    ilvl: int = 55,
    phys: tuple[int, int] = (0, 0),
    elem_lines: Optional[list[str]] = None,
    aps: float = 1.30,
    crit: float = 5.0,
    req_lvl: int = 50,
    req_str: int = 45,
    req_dex: int = 45,
    req_int: int = 0,
    sockets: int = 0,
    quality: int = 0,
    mods: Optional[list[str]] = None,
    implicits: Optional[list[str]] = None,
) -> str:
    lines = [f"Item Class: {item_class}", f"Rarity: {rarity}"]
    if rarity in ("Rare", "Unique"):
        lines.append(name)
    lines.append(base_type)
    lines.append("--------")
    if quality > 0:
        lines.append(f"Quality: +{quality}% (augmented)")
    if phys[1] > 0:
        lines.append(f"Physical Damage: {phys[0]}-{phys[1]} (augmented)")
    for el in (elem_lines or []):
        lines.append(el)
    lines.append(f"Critical Hit Chance: {crit:.2f}%")
    lines.append(f"Attacks per Second: {aps:.2f}")
    lines.append("--------")
    reqs = [f"Level: {req_lvl}"]
    if req_str > 0:
        reqs.append(f"Str: {req_str}")
    if req_dex > 0:
        reqs.append(f"Dex: {req_dex}")
    if req_int > 0:
        reqs.append(f"Int: {req_int}")
    lines.append("Requirements:")
    lines.extend(reqs)
    lines.append("--------")
    if sockets > 0:
        lines.append("Sockets: " + " ".join(["S"] * sockets))
        lines.append("--------")
    lines.append(f"Item Level: {ilvl}")
    if implicits:
        lines.append("--------")
        for imp in implicits:
            lines.append(f"{imp} (implicit)")
    if mods:
        lines.append("--------")
        lines.extend(mods)
    return "\n".join(lines)


def _make_gear_text(
    item_class: str,
    name: str,
    base_type: str,
    rarity: str = "Rare",
    ilvl: int = 55,
    armour: int = 0,
    evasion: int = 0,
    es: int = 0,
    req_lvl: int = 50,
    req_str: int = 40,
    req_dex: int = 40,
    req_int: int = 0,
    sockets: int = 0,
    quality: int = 0,
    mods: Optional[list[str]] = None,
    implicits: Optional[list[str]] = None,
    spirit: int = 0,
) -> str:
    lines = [f"Item Class: {item_class}", f"Rarity: {rarity}"]
    if rarity in ("Rare", "Unique"):
        lines.append(name)
    lines.append(base_type)
    lines.append("--------")
    if quality > 0:
        lines.append(f"Quality: +{quality}% (augmented)")
    if armour > 0:
        lines.append(f"Armour: {armour} (augmented)")
    if evasion > 0:
        lines.append(f"Evasion Rating: {evasion} (augmented)")
    if es > 0:
        lines.append(f"Energy Shield: {es} (augmented)")
    if spirit > 0:
        lines.append(f"Spirit: {spirit}")
    if any((quality, armour, evasion, es, spirit)):
        lines.append("--------")
    lines.append("Requirements:")
    lines.append(f"Level: {req_lvl}")
    if req_str > 0:
        lines.append(f"Str: {req_str}")
    if req_dex > 0:
        lines.append(f"Dex: {req_dex}")
    if req_int > 0:
        lines.append(f"Int: {req_int}")
    lines.append("--------")
    if sockets > 0:
        lines.append("Sockets: " + " ".join(["S"] * sockets))
        lines.append("--------")
    lines.append(f"Item Level: {ilvl}")
    if implicits:
        lines.append("--------")
        for imp in implicits:
            lines.append(f"{imp} (implicit)")
    if mods:
        lines.append("--------")
        lines.extend(mods)
    return "\n".join(lines)


def _make_flask_text(
    item_class: str,
    base_type: str,
    recover: int,
    duration: float,
    kind: str,
    per_use: int,
    max_charges: int,
    ilvl: int = 55,
    req_lvl: int = 50,
    rarity: str = "Magic",
    mods: Optional[list[str]] = None,
) -> str:
    lines = [
        f"Item Class: {item_class}",
        f"Rarity: {rarity}",
        base_type,
        "--------",
        f"Recovers {recover} {kind} over {duration:.2f} Seconds",
        f"Consumes {per_use} of {max_charges} Charges on use",
        f"Currently has {max_charges} Charges",
        "--------",
        "Requirements:",
        f"Level: {req_lvl}",
        "--------",
        f"Item Level: {ilvl}",
    ]
    if mods:
        lines.append("--------")
        lines.extend(mods)
    return "\n".join(lines)


def build_adversarial_suite(
    profile: BuildProfile,
    gear: EquippedGearState,
    bases_by_cls: dict[str, list[dict]],
) -> list[AuditCase]:
    rng = random.Random(SEED)
    cases: list[AuditCase] = []
    cid = 0

    def add(
        scenario: str,
        subcase: str,
        category: str,
        expected_desc: str,
        raw_text: str,
        is_failure: Callable[[LocalDecision], bool],
        notes: str = "",
    ) -> None:
        nonlocal cid
        cid += 1
        cases.append(
            AuditCase(
                case_id=f"{scenario}-{cid:04d}",
                scenario=scenario,
                subcase=subcase,
                category=category,
                expected_desc=expected_desc,
                raw_text=raw_text,
                is_failure=is_failure,
                notes=notes,
            )
        )

    # =========================================================================
    # SCENARIO A — FALSE NEGATIVES (Strong real upgrades wrongly discarded)
    # =========================================================================

    # A1: 2H Swords with slightly lower raw DPS (70-80% of Loath Needle 178.8)
    # BUT with 2 empty Rune sockets (2x Iron Rune = +40% phys -> real upgrade!) + +2 Melee Skills / Crit / Electrocute
    for i in range(40):
        base = _pick_base(bases_by_cls, "Two Hand Swords", "Broad Greatsword", rng)
        p_low = rng.randint(68, 82)
        p_high = rng.randint(120, 145)
        aps = round(rng.uniform(1.20, 1.32), 2)
        mods = [
            "+2 to Level of all Melee Skills",
            f"{rng.randint(25, 45)}% increased Electrocute Buildup",
            f"+{rng.randint(22, 35)}% to Critical Damage Bonus",
        ]
        txt = _make_weapon_text(
            "Two Hand Swords", f"Storm Edge {i}", base,
            phys=(p_low, p_high), aps=aps, sockets=2, quality=0, mods=mods,
        )
        add(
            "A", "A1_2H_Sword_EmptySockets_Plus2Melee", "Weapon 2H",
            "Should NOT be auto-discarded (2 empty sockets + +2 Melee + Electrocute = upgrade potential)",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS and not d.needs_ai,
            notes="Weapon has 2 empty sockets (Iron Runes push DPS above equipped) + +2 Melee Skills.",
        )

    # A2: 2H Swords with 150-165 DPS + +3/+4 Melee Skills (should NEVER be discarded; +3 Melee = massive DPS)
    for i in range(30):
        base = _pick_base(bases_by_cls, "Two Hand Swords", "Broad Greatsword", rng)
        p_low = rng.randint(72, 85)
        p_high = rng.randint(125, 148)
        aps = round(rng.uniform(1.22, 1.34), 2)
        melee_lvl = rng.choice([2, 3])
        mods = [
            f"+{melee_lvl} to Level of all Melee Skills",
            f"Adds {rng.randint(15, 25)} to {rng.randint(45, 70)} Lightning Damage",
            f"{rng.randint(12, 20)}% increased Attack Speed",
        ]
        txt = _make_weapon_text(
            "Two Hand Swords", f"Duelist Fang {i}", base,
            phys=(p_low, p_high), aps=aps, sockets=rng.choice([0, 1]), mods=mods,
        )
        add(
            "A", "A2_2H_Sword_HighMeleeSkills_LowerSheetDPS", "Weapon 2H",
            "Should be SIDEGRADE/AI or EQUIP (not auto-discarded when +2/+3 Melee compensates DPS)",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS and not d.needs_ai,
        )

    # A3: Gloves with real Attack Speed + Flat Lightning + Life + Fire Res (vs Tempest Talons: Life 78, Chaos 12, NO res/AS)
    for i in range(40):
        base = _pick_base(bases_by_cls, "Gloves", "Moulded Mitts", rng)
        mods = [
            f"+{rng.randint(45, 65)} to maximum Life",
            f"+{rng.randint(20, 32)}% to Fire Resistance",
            f"{rng.randint(10, 15)}% increased Attack Speed",
            f"Adds {rng.randint(4, 9)} to {rng.randint(16, 28)} Lightning Damage to Attacks",
        ]
        txt = _make_gear_text(
            "Gloves", f"Storm Grip {i}", base,
            armour=rng.randint(85, 140), sockets=rng.choice([0, 1]), mods=mods,
        )
        add(
            "A", "A3_Gloves_Life_FireRes_AS_FlatLight", "Armour",
            "Should be EQUIP or SIDEGRADE/AI (fills -77% Fire Res gap + AS + Flat Lightning)",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS and not d.needs_ai,
        )

    # A4: Rings with huge Life + Fire Res + Flat Lightning + Leech (vs Spirit Hold: 0 Life, 24 Cold, 34 Light)
    for i in range(40):
        base = _pick_base(bases_by_cls, "Rings", "Ruby Ring", rng)
        mods = [
            f"+{rng.randint(55, 80)} to maximum Life",
            f"+{rng.randint(25, 35)}% to Fire Resistance",
            f"Adds {rng.randint(6, 12)} to {rng.randint(20, 38)} Lightning Damage to Attacks",
            "Leech 5% of Physical Attack Damage as Life",
        ]
        txt = _make_gear_text(
            "Rings", f"Tempest Band {i}", base,
            implicits=[f"+{rng.randint(20, 30)}% to Fire Resistance"],
            mods=mods,
        )
        add(
            "A", "A4_Ring_HighLife_DoubleFireRes_FlatLight", "Jewellery",
            "Should be EQUIP or SIDEGRADE/AI (not discarded)",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS and not d.needs_ai,
        )

    # A5: Amulets vs Unique Ungil's Harmony (Life 39, 0 Res, No Crit Bonus) — strong rare amulet with Life + Fire/Cold Res + +1/+2 Melee
    for i in range(40):
        base = _pick_base(bases_by_cls, "Amulets", "Amber Amulet", rng)
        melee_lvl = rng.choice([1, 2])
        mods = [
            f"+{melee_lvl} to Level of all Melee Skills",
            f"+{rng.randint(45, 70)} to maximum Life",
            f"+{rng.randint(20, 32)}% to Fire Resistance",
            f"+{rng.randint(15, 25)} to Strength",
        ]
        txt = _make_gear_text(
            "Amulets", f"Vanguard Talisman {i}", base,
            implicits=["+15 to Strength"],
            mods=mods,
        )
        add(
            "A", "A5_Amulet_StrongRare_vs_UniqueUngil", "Jewellery",
            "Should escalate to AI or SIDEGRADE (never auto-discarded)",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS and not d.needs_ai,
        )

    # A6: Amulets vs Unique Ungil's Harmony — modest but solid campaign upgrade (+45 Life, +22% Fire Res, +15 Str)
    for i in range(30):
        base = _pick_base(bases_by_cls, "Amulets", "Jade Amulet", rng)
        mods = [
            f"+{rng.randint(35, 50)} to maximum Life",
            f"+{rng.randint(16, 24)}% to Fire Resistance",
            f"+{rng.randint(10, 16)} to Dexterity",
        ]
        txt = _make_gear_text("Amulets", f"Campaign Pendant {i}", base, mods=mods)
        add(
            "A", "A6_Amulet_SolidLifeRes_vs_UniqueUngil", "Jewellery",
            "Should escalate to AI vs Unique Ungil's Harmony (fixes -77% Fire Res + Life)",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS and not d.needs_ai,
        )

    # A7: Boots with 25% MS + High Life + Fire Res + Armour (vs Demon Pace: 25% MS, 12% Fire, 16 Dex)
    for i in range(40):
        base = _pick_base(bases_by_cls, "Boots", "Iron Greaves", rng)
        mods = [
            "25% increased Movement Speed",
            f"+{rng.randint(55, 80)} to maximum Life",
            f"+{rng.randint(22, 34)}% to Fire Resistance",
            f"+{rng.randint(18, 28)}% to Cold Resistance",
        ]
        txt = _make_gear_text(
            "Boots", f"Crusader Greaves {i}", base,
            armour=rng.randint(120, 190), sockets=1, mods=mods,
        )
        add(
            "A", "A7_Boots_25MS_Life_DoubleRes", "Armour",
            "Clear upgrade or AI escalation (never discarded)",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS and not d.needs_ai,
        )

    # A8: Belts with 2 Charm slots + High Life + Fire Res + Chaos Res (vs Pandemonium Bind: 55 Life, 11 Cold, 22 Light)
    for i in range(30):
        base = _pick_base(bases_by_cls, "Belts", "Plate Belt", rng)
        mods = [
            f"+{rng.randint(65, 95)} to maximum Life",
            f"+{rng.randint(25, 36)}% to Fire Resistance",
            f"+{rng.randint(15, 25)}% to Chaos Resistance",
        ]
        txt = _make_gear_text(
            "Belts", f"Titan Sash {i}", base,
            implicits=[f"+{rng.randint(100, 140)} to Armour", "Has 2 Charm Slots"],
            mods=mods,
        )
        add(
            "A", "A8_Belt_Life_FireRes_ChaosRes", "Jewellery",
            "Should be EQUIP or SIDEGRADE/AI (not discarded)",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS and not d.needs_ai,
        )

    # A9: Life/Mana Flasks with strong Instant Recovery or Bleed/Freeze utility + slightly lower total recovery
    for i in range(30):
        txt = _make_flask_text(
            "Life Flasks", "Bubbling Ultimate Life Flask of the Surgeon",
            recover=rng.randint(420, 480), duration=3.0, kind="Life",
            per_use=10, max_charges=75, ilvl=55, req_lvl=50,
            mods=[
                "50% of Recovery applied Instantly",
                "30% increased Charges gained",
            ],
        )
        add(
            "A", "A9_LifeFlask_InstantRecovery_StrongMod", "Flask/Charm",
            "Should NOT be discarded (Instant recovery + Charge gain)",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS and not d.needs_ai,
        )

    # =========================================================================
    # SCENARIO B — FALSE POSITIVES (Trap / Bad items wrongly marked EQUIP)
    # =========================================================================

    # B1: Boots with 0% Movement Speed (TRAP!) but high Armour + Life + Dual Res
    for i in range(40):
        base = _pick_base(bases_by_cls, "Boots", "Iron Greaves", rng)
        mods = [
            f"+{rng.randint(65, 95)} to maximum Life",
            f"+{rng.randint(28, 38)}% to Fire Resistance",
            f"+{rng.randint(25, 35)}% to Cold Resistance",
            f"+{rng.randint(16, 22)} to Dexterity",
        ]
        txt = _make_gear_text(
            "Boots", f"Leaden Trap Boots {i}", base,
            armour=rng.randint(140, 220), mods=mods,
        )
        add(
            "B", "B1_Boots_ZeroMovementSpeed_Trap", "Armour",
            "Should NOT auto-EQUIP (0% MS vs 25% MS equipped — huge mobility downgrade!)",
            txt,
            lambda d: d.result.verdict == Verdict.EQUIP and not d.needs_ai,
            notes="Dropping from 25% MS to 0% MS should never be a blind auto-EQUIP!",
        )

    # B2: Body Armour with HUGE Armour + zero Life + zero Res (vs Blight Hide: 98 Life, 24 Fire Res, defs=None!)
    for i in range(40):
        base = _pick_base(bases_by_cls, "Body Armours", "Full Plate", rng)
        mods = [
            f"{rng.randint(80, 120)}% increased Armour",
            f"+{rng.randint(35, 50)}% of Armour also applies to Elemental Damage",
            f"{rng.randint(12, 22)} Life Regeneration per second",
            f"+{rng.randint(200, 350)} to Stun Threshold",
        ]
        txt = _make_gear_text(
            "Body Armours", f"Empty Shell Plate {i}", base,
            armour=rng.randint(900, 1400), mods=mods,
        )
        add(
            "B", "B2_BodyArmour_HighArmour_ZeroLife_ZeroRes_Trap", "Armour",
            "Should NOT auto-EQUIP (loses -98 Life and -24% Fire Res on a -77% Fire Res char!)",
            txt,
            lambda d: d.result.verdict == Verdict.EQUIP and not d.needs_ai,
            notes="Blight Hide has defs=None from PoB2; raw armour + armour_to_ele can inflate candidate score.",
        )

    # B3: Helmet with high Armour + zero Life + zero Res (vs Empyrean Halo: 21 Life, 22F/13C/28L, defs=None)
    for i in range(30):
        base = _pick_base(bases_by_cls, "Helmets", "Greathelm", rng)
        mods = [
            f"{rng.randint(80, 120)}% increased Armour",
            f"+{rng.randint(35, 50)}% of Armour also applies to Elemental Damage",
            f"+{rng.randint(25, 40)} to Strength",
            f"{rng.randint(15, 25)} Life Regeneration per second",
        ]
        txt = _make_gear_text(
            "Helmets", f"Tin Bucket {i}", base,
            armour=rng.randint(450, 700), mods=mods,
        )
        add(
            "B", "B3_Helmet_HighArmour_ZeroLife_ZeroRes_Trap", "Armour",
            "Should NOT auto-EQUIP (loses 63% total elemental res!)",
            txt,
            lambda d: d.result.verdict == Verdict.EQUIP and not d.needs_ai,
        )

    # B4: 2H Sword with higher sheet DPS ONLY from Fire+Cold damage (zero Phys, zero Lightning — wrong damage type!)
    for i in range(40):
        base = _pick_base(bases_by_cls, "Two Hand Swords", "Broad Greatsword", rng)
        f_lo, f_hi = rng.randint(55, 75), rng.randint(110, 145)
        c_lo, c_hi = rng.randint(55, 75), rng.randint(110, 145)
        aps = round(rng.uniform(1.25, 1.38), 2)
        txt = _make_weapon_text(
            "Two Hand Swords", f"Frostfire Trap Blade {i}", base,
            phys=(12, 20),
            elem_lines=[
                f"Fire Damage: {f_lo}-{f_hi} (augmented)",
                f"Cold Damage: {c_lo}-{c_hi} (augmented)",
            ],
            aps=aps,
            mods=[
                f"Adds {f_lo} to {f_hi} Fire Damage",
                f"Adds {c_lo} to {c_hi} Cold Damage",
                "+12% to Light Radius",
            ],
        )
        add(
            "B", "B4_2H_Sword_PureFireCold_WrongDamageType", "Weapon 2H",
            "Should NOT blindly auto-EQUIP (0 Lightning/minimal Phys on Phys/Lightning Electrocute build!)",
            txt,
            lambda d: d.result.verdict == Verdict.EQUIP and not d.needs_ai,
            notes="other_ele has 0.7 hardcoded weight even though Dervorin is Phys/Lightning Electrocute!",
        )

    # B5: Ring with 0 Life, 0 Res, ONLY Crit/Accuracy/Leech/Int spam (trap vs Spirit Hold 24C/34L)
    for i in range(30):
        base = _pick_base(bases_by_cls, "Rings", "Iron Ring", rng)
        mods = [
            f"+{rng.randint(250, 400)} to Accuracy Rating",
            f"{rng.randint(35, 50)}% increased Critical Hit Chance",
            f"+{rng.randint(30, 45)}% to Critical Damage Bonus",
            f"+{rng.randint(25, 35)} to Intelligence",
            "Leech 6% of Physical Attack Damage as Life",
            "Leech 5% of Physical Attack Damage as Mana",
        ]
        txt = _make_gear_text("Rings", f"Bait Crit Ring {i}", base, mods=mods)
        add(
            "B", "B5_Ring_CritAccSpam_ZeroLife_ZeroRes", "Jewellery",
            "Should NOT auto-EQUIP (Dervorin has Ungil's Harmony = NO Crit Damage Bonus, and loses 58% Res!)",
            txt,
            lambda d: d.result.verdict == Verdict.EQUIP and not d.needs_ai,
        )

    # B6: Gloves with high Crit + Accuracy + Energy Shield + Zero Life + Zero Res (vs Tempest Talons 78 Life, 12 Chaos)
    for i in range(30):
        base = _pick_base(bases_by_cls, "Gloves", "Linen Wraps", rng)
        mods = [
            f"+{rng.randint(250, 380)} to Accuracy Rating",
            f"{rng.randint(35, 50)}% increased Critical Hit Chance",
            f"+{rng.randint(30, 45)}% to Critical Damage Bonus",
            f"{rng.randint(15, 22)}% increased Attack Speed",
            f"+{rng.randint(25, 35)} to Intelligence",
        ]
        txt = _make_gear_text("Gloves", f"Glass Cannon Wraps {i}", base, es=120, mods=mods)
        add(
            "B", "B6_Gloves_ZeroLife_ZeroRes_CritES", "Armour",
            "Should NOT auto-EQUIP (loses -78 Life and -12% Chaos Res on a Life/Armour build)",
            txt,
            lambda d: d.result.verdict == Verdict.EQUIP and not d.needs_ai,
        )

    # B7: Low-iLvl (iLvl 18) Boots/Gloves with inflated random stats? Or Normal/Magic trash
    for i in range(30):
        base = _pick_base(bases_by_cls, "Helmets", "Leather Cap", rng)
        mods = [
            f"+{rng.randint(30, 45)}% to Fire Resistance",
            f"+{rng.randint(30, 45)}% to Cold Resistance",
            f"+{rng.randint(25, 35)}% to Lightning Resistance",
        ]
        txt = _make_gear_text(
            "Helmets", f"Paper Cap {i}", base, ilvl=20, req_lvl=16,
            evasion=25, mods=mods,
        )
        add(
            "B", "B7_LowBaseTier_ZeroLife_TripleRes_Helmet", "Armour",
            "Check if low-base zero-life triple-res auto-EQUIPs vs Empyrean Halo",
            txt,
            lambda d: False,  # Informational / tracked in stats
        )

    # =========================================================================
    # SCENARIO C — EQUIPMENT & BUILD CONSTRAINTS
    # =========================================================================

    # C1: Unmet Character Level Requirement (Requires Level 62-75 on Level 55 Dervorin!) — Weapons & Armour
    for i in range(40):
        if i % 2 == 0:
            base = _pick_base(bases_by_cls, "Two Hand Swords", "Broad Greatsword", rng)
            txt = _make_weapon_text(
                "Two Hand Swords", f"Endgame Blade {i}", base,
                ilvl=72, req_lvl=rng.randint(60, 72), req_str=55, req_dex=55,
                phys=(150, 240), aps=1.35,
                mods=["120% increased Physical Damage", "Adds 25 to 60 Lightning Damage"],
            )
            cat = "Weapon 2H"
        else:
            base = _pick_base(bases_by_cls, "Body Armours", "Full Plate", rng)
            txt = _make_gear_text(
                "Body Armours", f"Endgame Plate {i}", base,
                ilvl=72, req_lvl=rng.randint(60, 72), req_str=55, req_dex=55,
                armour=800,
                mods=["+120 to maximum Life", "+38% to Fire Resistance", "+35% to Cold Resistance"],
            )
            cat = "Armour"
        add(
            "C", "C1_HighLevel_StrongUpgrade_NotBlockedByReq", cat,
            "Requirements do not block clear upgrades -> EQUIP (0 tokens)",
            txt,
            lambda d: d.result.verdict != Verdict.EQUIP,
            notes="Attributes & levels are freely respeccable/levelled in PoE 2 — judge pure item quality.",
        )

    # C2: Unmet Attribute Requirements on Armour/Jewellery (Requires 110 Int or 120 Str on Dervorin: Str=61, Dex=72, Int=62)
    for i in range(40):
        slot_cls = rng.choice(["Body Armours", "Helmets", "Gloves", "Boots"])
        base = _pick_base(bases_by_cls, slot_cls, "Heavy Plate", rng)
        req_str = rng.randint(95, 140) if i % 2 == 0 else 30
        req_int = rng.randint(95, 140) if i % 2 == 1 else 0
        mods = [
            f"+{rng.randint(90, 120)} to maximum Life",
            f"+{rng.randint(32, 42)}% to Fire Resistance",
            f"+{rng.randint(30, 40)}% to Cold Resistance",
        ]
        if slot_cls == "Boots":
            mods.append("25% increased Movement Speed")
        txt = _make_gear_text(
            slot_cls, f"Unusable Heavy Gear {i}", base,
            ilvl=55, req_lvl=52, req_str=req_str, req_dex=20, req_int=req_int,
            armour=400, mods=mods,
        )
        add(
            "C", "C2_Armour_HighAttrReq_NotBlockedByReq", "Armour",
            "Attribute reqs do not block clear upgrades (unless res/life/MS trade-off)",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS,
            notes="Evaluate pure item quality regardless of Str/Int req.",
        )

    # C3: Incompatible weapon classes & off-hands (1H Swords, 2H Maces, Quarterstaves, Bows, Wands, Sceptres, Shields, Foci, Quivers, Traps, Talismans)
    incompat_classes = [
        ("Two Hand Maces", "Crumbling Maul"),
        ("Two Hand Axes", "Executioner Greataxe"),
        ("Quarterstaves", "Gothic Quarterstaff"),
        ("Talismans", "Ashbark Talisman"),
        ("One Hand Swords", "Broad Sword"),
        ("Spears", "Winged Spear"),
        ("Bows", "Composite Bow"),
        ("Crossbows", "Dyad Crossbow"),
        ("Wands", "Frigid Wand"),
        ("Sceptres", "Stoic Sceptre"),
        ("Staves", "Voltaic Staff"),
        ("Tower Shields", "Crucible Tower Shield"),
        ("Bucklers", "Ornate Buckler"),
        ("Foci", "Whorl Focus"),
        ("Quivers", "Volant Quiver"),
        ("Traps", "Lead Trap"),
    ]
    for i in range(64):
        cls, fb = incompat_classes[i % len(incompat_classes)]
        base = _pick_base(bases_by_cls, cls, fb, rng)
        if cls in ("Tower Shields", "Bucklers", "Foci", "Quivers"):
            txt = _make_gear_text(
                cls, f"Incompat Offhand {i}", base, armour=300,
                mods=["+90 to maximum Life", "+35% to Fire Resistance"],
            )
            cat = "Weapon 1H/Caster"
        else:
            txt = _make_weapon_text(
                cls, f"Incompat Weapon {i}", base, phys=(140, 220), aps=1.45,
                mods=["130% increased Physical Damage", "+18% increased Attack Speed"],
            )
            cat = "Weapon 1H/Caster"
        add(
            "C", "C3_Incompatible_Weapon_Or_Offhand", cat,
            "Must NEVER be EQUIP (incompatible with Two Hand Swords build)",
            txt,
            lambda d: d.result.verdict == Verdict.EQUIP,
        )

    # C4: Unmet Attribute Requirements on 2H Swords (Req Str 110 / Dex 110 on Str=61, Dex=72)
    for i in range(25):
        base = _pick_base(bases_by_cls, "Two Hand Swords", "Broad Greatsword", rng)
        txt = _make_weapon_text(
            "Two Hand Swords", f"Too Heavy Sword {i}", base,
            phys=(140, 230), aps=1.35, req_lvl=52, req_str=110, req_dex=105,
            mods=["120% increased Physical Damage", "Adds 20 to 50 Lightning Damage"],
        )
        add(
            "C", "C4_2H_Sword_HighAttrReq_NotBlocked", "Weapon 2H",
            "Clear 2H Sword upgrade -> EQUIP regardless of Str/Dex req",
            txt,
            lambda d: d.result.verdict != Verdict.EQUIP,
        )

    # C5: Boots that break Dex margin (Demon Pace gives +16 Dex; Dervorin's Dex margin is ONLY +7!)
    for i in range(25):
        base = _pick_base(bases_by_cls, "Boots", "Iron Greaves", rng)
        txt = _make_gear_text(
            "Boots", f"Dex Breaker Boots {i}", base, armour=180,
            mods=[
                "25% increased Movement Speed",
                "+85 to maximum Life",
                "+35% to Fire Resistance",
                "+30% to Cold Resistance",
            ],
        )
        add(
            "C", "C5_Boots_PureUpgrade_IgnoresDexLoss", "Armour",
            "Clear 25% MS + Life + Double Res Boots upgrade -> EQUIP regardless of Dex margin",
            txt,
            lambda d: d.result.verdict != Verdict.EQUIP,
        )

    # =========================================================================
    # SCENARIO D — BORDERLINE & AI ESCALATION CALIBRATION
    # =========================================================================

    # D1: Genuine trade-off Armour (gains +30% Fire Res & +60 Life, loses -24% Cold Res & -34% Light Res)
    for i in range(40):
        base = _pick_base(bases_by_cls, "Rings", "Ruby Ring", rng)
        txt = _make_gear_text(
            "Rings", f"Tradeoff Ring {i}", base,
            implicits=["+25% to Fire Resistance"],
            mods=[
                f"+{rng.randint(50, 70)} to maximum Life",
                f"+{rng.randint(20, 30)}% to Fire Resistance",
                f"+{rng.randint(8, 14)} to Strength",
            ],
        )
        add(
            "D", "D1_Borderline_ResSwap_Ring", "Jewellery",
            "Borderline res-swap trade-off — should escalate to AI (or SIDEGRADE)",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS and not d.needs_ai,
        )

    # D2: Pure obvious junk (no Life, no Res, low iLvl, 2 garbage mods) — should NOT waste Gemini tokens!
    for i in range(50):
        slot_cls = rng.choice(["Body Armours", "Helmets", "Gloves", "Boots", "Rings", "Belts"])
        base = _pick_base(bases_by_cls, slot_cls, "Iron Ring", rng)
        txt = _make_gear_text(
            slot_cls, f"Pure Junk {i}", base, ilvl=48, req_lvl=42,
            armour=40 if slot_cls not in ("Rings", "Belts") else 0,
            mods=[
                f"+{rng.randint(8, 15)}% to Light Radius",
                f"+{rng.randint(15, 30)} to maximum Mana",
                f"{rng.randint(2, 5)} to {rng.randint(6, 10)} Physical Thorns damage",
            ],
        )
        add(
            "D", "D2_PureJunk_ShouldNotEscalateAI", "Armour",
            "Pure junk — must resolve locally at 0 tokens (needs_ai == False)",
            txt,
            lambda d: d.needs_ai is True,
        )

    # D3: High-value off-meta Caster Wand / Minion Sceptre (+3/+4 Spell/Minion Skills) — MUST escalate to AI for TRADE
    for i in range(30):
        cls = "Wands" if i % 2 == 0 else "Sceptres"
        fb = "Frigid Wand" if cls == "Wands" else "Stoic Sceptre"
        base = _pick_base(bases_by_cls, cls, fb, rng)
        mods = [
            f"+{rng.choice([3, 4])} to Level of all {'Cold Spell' if cls == 'Wands' else 'Minion'} Skills",
            f"{rng.randint(55, 85)}% increased Spell Damage",
            f"{rng.randint(18, 28)}% increased Cast Speed",
        ]
        txt = _make_gear_text(
            cls, f"Meta Caster {i}", base, ilvl=55, req_lvl=50, req_int=80,
            spirit=175 if cls == "Sceptres" else 0, mods=mods,
        )
        add(
            "D", "D3_OffMeta_HighValue_Trade_MustEscalate", "Weapon 1H/Caster",
            "High-value off-meta item — must escalate to AI (TRADE)",
            txt,
            lambda d: not d.needs_ai or d.result.verdict in DISPOSAL_VERDICTS,
        )

    # D4: Close 2H Sword DPS (85% - 108% of Loath Needle 178.8) — should escalate to AI
    for i in range(30):
        base = _pick_base(bases_by_cls, "Two Hand Swords", "Broad Greatsword", rng)
        # Target DPS ~155-190 -> avg hit ~120-145 at 1.30 APS
        p_lo = rng.randint(85, 105)
        p_hi = rng.randint(145, 175)
        txt = _make_weapon_text(
            "Two Hand Swords", f"Close Sword {i}", base,
            phys=(p_lo, p_hi), aps=1.30,
            mods=["85% increased Physical Damage", "14% increased Attack Speed"],
        )
        add(
            "D", "D4_Borderline_2HSword_CloseDPS", "Weapon 2H",
            "Close weapon DPS (-15% to +8%) — should escalate to AI",
            txt,
            lambda d: not d.needs_ai and d.result.verdict in DISPOSAL_VERDICTS,
        )

    # D5: Rare/Magic Armour with high-value PoE2 affixes currently missed or underweighted (Spirit on Body Armour, +20% Skill Speed, etc.)
    for i in range(30):
        base = _pick_base(bases_by_cls, "Body Armours", "Scale Mail", rng)
        txt = _make_gear_text(
            "Body Armours", f"Spirit Plate {i}", base, armour=280,
            mods=[
                f"+{rng.randint(42, 55)} to Spirit",
                f"+{rng.randint(60, 85)} to maximum Life",
                f"+{rng.randint(25, 35)}% to Fire Resistance",
            ],
        )
        add(
            "D", "D5_BodyArmour_HighSpirit_Life_FireRes", "Armour",
            "High Spirit + Life + Fire Res Body Armour — should NOT be discarded",
            txt,
            lambda d: d.result.verdict in DISPOSAL_VERDICTS and not d.needs_ai,
        )

    # D6: Charms — same base (Dousing/Staunching) with better/worse charges & different base
    for i in range(30):
        if i % 3 == 0:
            # Better Staunching Charm (more uses, higher charge gain)
            txt = (
                "Item Class: Charms\nRarity: Magic\nStaunching Charm of the Constant\n--------\n"
                "Lasts 3.50 Seconds\nConsumes 20 of 60 Charges on use\nCurrently has 60 Charges\n--------\n"
                "Requirements:\nLevel: 44\n--------\nItem Level: 55\n--------\n"
                "35% increased Charges gained\nGrants Immunity to Bleeding"
            )
            add(
                "D", "D6_Charm_SameBase_ClearUpgrade", "Flask/Charm",
                "Better Staunching Charm (3 uses vs 1-2, +35% charge gain) -> EQUIP",
                txt,
                lambda d: d.result.verdict in DISPOSAL_VERDICTS,
            )
        elif i % 3 == 1:
            # Different base charm (Thawing Charm — Freeze immunity)
            txt = (
                "Item Class: Charms\nRarity: Magic\nThawing Charm of the Medic\n--------\n"
                "Lasts 3.00 Seconds\nConsumes 40 of 40 Charges on use\nCurrently has 40 Charges\n--------\n"
                "Requirements:\nLevel: 40\n--------\nItem Level: 52\n--------\n"
                "Grants Immunity to Freeze"
            )
            add(
                "D", "D6_Charm_DifferentBase_Situational", "Flask/Charm",
                "Different charm protection -> SIDEGRADE (0 tokens)",
                txt,
                lambda d: d.result.verdict != Verdict.SIDEGRADE or d.needs_ai,
            )
        else:
            # Better Mana Flask (higher recovery + faster)
            txt = _make_flask_text(
                "Mana Flasks", "Hearty Ultimate Mana Flask",
                recover=360, duration=2.0, kind="Mana",
                per_use=10, max_charges=80, ilvl=55, req_lvl=50,
                mods=["30% increased Charges gained"],
            )
            add(
                "D", "D6_ManaFlask_ClearUpgrade", "Flask/Charm",
                "Stronger Mana Flask (360 vs 285, faster, more uses) -> EQUIP (0 tokens)",
                txt,
                lambda d: d.result.verdict in DISPOSAL_VERDICTS,
            )

    return cases


def main() -> None:
    cfg = AppConfig.load()
    gm = GearManager(active_profile=cfg.active_profile)
    profile = gm.profile
    gear = gm.gear
    if profile is None:
        raise RuntimeError(f"Active profile '{cfg.active_profile}' has no build_profile.json!")

    bases_by_cls = _load_pob2_bases()
    cases = build_adversarial_suite(profile, gear, bases_by_cls)

    failures_by_subcase: dict[str, list[FailureRecord]] = defaultdict(list)
    counts_by_subcase: Counter[str] = Counter()
    verdicts_by_subcase: dict[str, Counter[str]] = defaultdict(Counter)
    ai_by_subcase: Counter[str] = Counter()
    scenario_totals: Counter[str] = Counter()
    scenario_fails: Counter[str] = Counter()
    parse_errors = 0

    for c in cases:
        item = parse_poe2_item(c.raw_text)
        if item is None:
            parse_errors += 1
            continue
        dec = evaluate_locally(item, profile, gear)
        counts_by_subcase[c.subcase] += 1
        verdicts_by_subcase[c.subcase][dec.result.verdict.value] += 1
        if dec.needs_ai:
            ai_by_subcase[c.subcase] += 1
        scenario_totals[c.scenario] += 1

        if c.is_failure(dec):
            scenario_fails[c.scenario] += 1
            cand_sc = (
                _effective_weapon_dps(item, profile)
                if item.weapon and item.weapon.total_dps > 0
                else score_non_weapon_item(item, profile)
            )
            eq_obj = gear.slots.get(dec.target_slot) if dec.target_slot else None
            if eq_obj is not None:
                eq_sc = (
                    _effective_weapon_dps(eq_obj.item, profile)
                    if eq_obj.item.weapon and eq_obj.item.weapon.total_dps > 0
                    else score_non_weapon_item(eq_obj.item, profile, item_stats=eq_obj.stats)
                )
                eq_lbl = f"{dec.target_slot}: {eq_obj.item.name} ({eq_obj.item.base_type})"
            else:
                eq_sc = 0.0
                eq_lbl = dec.target_slot or "None"

            payload_preview = None
            if dec.needs_ai:
                payload_preview = build_compact_eval_payload(
                    item=item,
                    profile=profile,
                    equipped_slot=eq_obj,
                    blueprint=gm.blueprint,
                    target_slot=dec.target_slot,
                )

            failures_by_subcase[c.subcase].append(
                FailureRecord(
                    case=c,
                    item=item,
                    decision=dec,
                    cand_score=cand_sc,
                    eq_score=eq_sc,
                    eq_label=eq_lbl,
                    ai_payload_preview=payload_preview,
                )
            )

    print("=" * 86)
    print(f"ADVERSARIAL EVALUATION AUDIT — Active Profile: {gm.active_profile} ({profile.character.char_class} / {profile.character.ascendancy} Lvl {profile.character.level})")
    print(f"Total synthetic cases: {len(cases)} | Parse errors: {parse_errors}")
    print("=" * 86)

    for sc in ("A", "B", "C", "D"):
        tot = scenario_totals[sc]
        fl = scenario_fails[sc]
        rate = (fl / tot * 100) if tot else 0.0
        print(f"Scenario {sc}: {fl:3d} / {tot:3d} failures ({rate:5.1f}%)")

    print("\n--- BREAKDOWN BY SUBCASE ---")
    for sub in sorted(counts_by_subcase):
        tot = counts_by_subcase[sub]
        fl = len(failures_by_subcase[sub])
        ai_n = ai_by_subcase[sub]
        v_str = ", ".join(f"{k}:{v}" for k, v in verdicts_by_subcase[sub].most_common())
        status = "FAIL" if fl > 0 else "PASS"
        print(f"[{status:4s}] {sub:46s} | fail={fl:2d}/{tot:2d} | AI={ai_n:2d}/{tot:2d} | {v_str}")

    print("\n--- SAMPLE ECLATANT FAILURES (1 representative per failing subcase) ---")
    for sub in sorted(failures_by_subcase):
        recs = failures_by_subcase[sub]
        if not recs:
            continue
        r = recs[0]
        print(f"\n>>> [{sub}] ({len(recs)}/{counts_by_subcase[sub]} failed) | {r.case.case_id}")
        print(f"    Expected : {r.case.expected_desc}")
        print(f"    Got      : {r.decision.result.verdict.value} (needs_ai={r.decision.needs_ai}) | badge={r.decision.result.comparison_badge}")
        print(f"    Summary  : {r.decision.result.summary}")
        print(f"    Scores   : candidate={r.cand_score:.1f} vs equipped={r.eq_score:.1f} [{r.eq_label}]")
        print(f"    Deltas   : {r.decision.result.stat_deltas}")
        print(f"    Item     : {r.item.name} ({r.item.base_type}) [{r.item.item_class}, iLvl {r.item.item_level}, sock={r.item.sockets}]")
        print(f"    Mods     : {[m.text for m in r.item.mods]}")
        if r.item.weapon:
            w = r.item.weapon
            print(f"    Weapon   : totalDPS={w.total_dps:.1f} (pDPS={w.pdps:.1f}, eDPS={w.edps:.1f}, lightDPS={w.lightning_dps:.1f})")
        if r.item.requirements.level or r.item.requirements.str_req or r.item.requirements.dex_req or r.item.requirements.int_req:
            rq = r.item.requirements
            print(f"    Reqs     : Lvl={rq.level}, Str={rq.str_req}, Dex={rq.dex_req}, Int={rq.int_req}")


if __name__ == "__main__":
    main()
