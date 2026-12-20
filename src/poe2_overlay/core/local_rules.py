"""Tier 1: Fast deterministic local rules, weighted scoring, and off-meta trade heuristics (<1ms, 0 tokens)."""

from __future__ import annotations

import re
from typing import Optional

from poe2_overlay.core.disposal_rules import (
    LocalDecision,
    check_normal_chance_base,
    evaluate_magic_craft_potential,
    get_progression_stage,
    load_chance_bases as _load_chance_bases,
    pick_disposal_verdict,
)
from poe2_overlay.core.flask_charm_rules import (
    compare_flask_or_charm,
    extract_flask_charm_metrics,
)
from poe2_overlay.core.item_taxonomy import (
    is_caster_weapon,
    is_offhand_class,
    is_socketable_armour,
    is_two_handed_weapon,
    is_weapon_class,
    map_item_class_to_slot,
    recommend_best_rune,
)
from poe2_overlay.core.models import (
    BuildBlueprint,
    BuildProfile,
    EquippedGearState,
    EquippedSlotItem,
    EvalResult,
    ExtractedItemStats,
    ItemRarity,
    ParsedItem,
    Verdict,
)
from poe2_overlay.core.stat_extractor import STAT_NORMS, extract_item_stats
from poe2_overlay.stat_aggregator import apply_keystone_weight_adjustments, has_keystone

RULES_VERSION = "v11"

__all__ = [
    "RULES_VERSION",
    "LocalDecision",
    "_RE_SKILL_LEVEL",
    "_load_chance_bases",
    "check_normal_chance_base",
    "detect_offmeta_trade_signals",
    "evaluate_locally",
    "evaluate_magic_craft_potential",
    "extract_flask_charm_metrics",
    "get_progression_stage",
    "pick_disposal_verdict",
    "score_non_weapon_item",
]

_RE_SKILL_LEVEL = re.compile(
    r"\+(\d+)\s+to\s+Level\s+of\s+all\s+(Minion|Spell|Lightning|Fire|Cold|Physical|Chaos|Projectile|Melee|Attack|Mark|Trap)(?:\s+Spell)?\s+Skills",
    re.IGNORECASE,
)
_RE_RARITY_MOD = re.compile(r"(\d+)%\s+increased\s+Rarity\s+of\s+Items\s+found", re.IGNORECASE)
_RE_ELECTROCUTE = re.compile(r"(\d+)%\s+increased\s+Electrocute", re.IGNORECASE)
_RE_MELEE_LVL = re.compile(r"\+(\d+)\s+to\s+Level\s+of\s+all\s+Melee\s+Skills", re.IGNORECASE)
_RE_FLAT_DMG = re.compile(
    r"Adds\s+(\d+)\s+to\s+(\d+)\s+(Physical|Lightning|Fire|Cold)\s+Damage", re.IGNORECASE
)
_RE_CRIT_CHANCE = re.compile(
    r"(\d+)%\s+increased\s+Critical\s+(?:Hit|Strike)\s+Chance",
    re.IGNORECASE,
)
_RE_INC_ELE_DMG = re.compile(
    r"(\d+)%\s+increased\s+(Lightning|Fire|Cold)\s+Damage", re.IGNORECASE
)
_RE_LEECH = re.compile(
    r"Leech\s+(\d+(?:\.\d+)?)%\s+of\s+Physical\s+Attack\s+Damage\s+as\s+(Life|Mana)", re.IGNORECASE
)
_RE_ACCURACY = re.compile(r"\+(\d+)\s+to\s+Accuracy\s+Rating", re.IGNORECASE)


def _weapon_damage_type_weights(profile: BuildProfile) -> tuple[dict[str, float], set[str]]:
    """Derive damage-type weights dynamically from BuildProfile weights, archetype & skills (build-agnostic)."""
    w = profile.stat_weights
    blob = " ".join(
        [profile.character.archetype or "", *profile.character.skills]
    ).lower()

    preferred: set[str] = set()
    if w.get("weapon_pdps", 0.0) >= 0.6 or w.get("physical_damage", 0.0) >= 0.5 or any(
        k in blob for k in ("phys", "bleed", "impale", "brutal")
    ):
        preferred.add("physical")
    if (
        w.get("weapon_lightning_dps", 0.0) >= 0.5
        or w.get("lightning_damage", 0.0) >= 0.5
        or w.get("electrocute_buildup", 0.0) >= 0.5
        or any(k in blob for k in ("lightning", "shock", "electrocute", "storm", "spark", "arc", "conduit", "volt"))
    ):
        preferred.add("lightning")
    if w.get("weapon_fire_dps", 0.0) >= 0.5 or w.get("fire_damage", 0.0) >= 0.5 or any(
        k in blob for k in ("fire", "ignite", "flame", "ember", "infernal", "incinerate")
    ):
        preferred.add("fire")
    if w.get("weapon_cold_dps", 0.0) >= 0.5 or w.get("cold_damage", 0.0) >= 0.5 or any(
        k in blob for k in ("cold", "freeze", "frost", "chill", "ice", "winter")
    ):
        preferred.add("cold")
    if w.get("weapon_chaos_dps", 0.0) >= 0.5 or w.get("chaos_damage", 0.0) >= 0.5 or any(
        k in blob for k in ("chaos", "poison", "wither", "contagion", "hex")
    ):
        preferred.add("chaos")

    if not preferred:
        # Generic / unsynced build: keep all damage types balanced
        return {k: 0.85 for k in ("physical", "lightning", "fire", "cold", "chaos")}, set()

    off_type_weight = 0.30
    weights = {
        "physical": w.get("weapon_pdps", 0.9) if "physical" in preferred else off_type_weight,
        "lightning": w.get("weapon_lightning_dps", 0.85) if "lightning" in preferred else off_type_weight,
        "fire": w.get("weapon_fire_dps", 0.85) if "fire" in preferred else off_type_weight,
        "cold": w.get("weapon_cold_dps", 0.85) if "cold" in preferred else off_type_weight,
        "chaos": w.get("weapon_chaos_dps", 0.85) if "chaos" in preferred else off_type_weight,
    }
    return weights, preferred


def _has_strong_defense_and_life_upgrade(
    item: ParsedItem,
    equipped: EquippedSlotItem,
    cand_stats: ExtractedItemStats,
    profile: BuildProfile,
) -> bool:
    """Return True when armour gives a major upgrade on the build's primary defense AND >= +50 net Life."""
    w = apply_keystone_weight_adjustments(profile.stat_weights, profile.active_keystones)
    if w.get("max_life", 0.8) < 0.5:
        return False
    if (cand_stats.max_life - equipped.stats.max_life) < 50:
        return False
    if item.defenses is None:
        return False

    eq_d = equipped.item.defenses
    eq_ar = eq_d.armour if eq_d is not None else 0
    eq_ev = eq_d.evasion if eq_d is not None else 0
    eq_es = eq_d.energy_shield if eq_d is not None else 0

    if has_keystone(profile.active_keystones, "Iron Reflexes"):
        cand_eff_ar = item.defenses.armour + item.defenses.evasion
        eq_eff_ar = eq_ar + eq_ev
        if w.get("armour", 0.0) >= 0.6 and (cand_eff_ar - eq_eff_ar) >= 150:
            return True
    if w.get("armour", 0.0) >= 0.6 and (item.defenses.armour - eq_ar) >= 150:
        return True
    if w.get("evasion", 0.0) >= 0.6 and (item.defenses.evasion - eq_ev) >= 150:
        return True
    if w.get("energy_shield", 0.0) >= 0.6 and (item.defenses.energy_shield - eq_es) >= 80:
        return True
    return False


def _gear_has_no_crit_bonus(gear: EquippedGearState) -> bool:
    """Detect equipped Uniques like Ungil's Harmony that disable Critical Damage Bonus."""
    for eq in gear.slots.values():
        for mod in eq.item.mods:
            if "no critical damage bonus" in mod.text.lower():
                return True
    return False


def detect_offmeta_trade_signals(
    item: ParsedItem,
    item_stats: Optional[ExtractedItemStats] = None,
) -> list[str]:
    """Detect high-value PoE 2 modifiers sought by meta builds on the trade market."""
    signals: list[str] = []
    if item.rarity == ItemRarity.UNIQUE:
        signals.append("Unique item")

    stats = item_stats or extract_item_stats(item)
    cls_low = item.item_class.lower()
    if "sceptre" in cls_low:
        if stats.spirit >= 165:
            signals.append(f"High Spirit Sceptre ({stats.spirit})")
    elif stats.spirit >= 40:
        signals.append(f"+{stats.spirit} Spirit")
    if stats.movement_speed >= 30:
        signals.append(f"{stats.movement_speed}% Movement Speed")

    if item.defenses:
        if "body" in cls_low and item.defenses.energy_shield >= 350:
            signals.append(f"High ES ({item.defenses.energy_shield})")
        elif item.defenses.energy_shield >= 180:
            signals.append(f"High ES ({item.defenses.energy_shield})")

    for mod in item.mods:
        if m := _RE_SKILL_LEVEL.search(mod.text):
            lvl = int(m.group(1))
            tag = m.group(2)
            min_lvl = 3 if (is_weapon_class(cls_low) and tag.lower() in ("melee", "attack")) else 2
            if lvl >= min_lvl:
                signals.append(f"+{lvl} {tag} Skills")
        if m := _RE_RARITY_MOD.search(mod.text):
            if int(m.group(1)) >= 35:
                signals.append(f"{m.group(1)}% Item Rarity")

    return signals


def score_non_weapon_item(
    item: ParsedItem,
    profile: BuildProfile,
    item_stats: Optional[ExtractedItemStats] = None,
    ignore_defenses: bool = False,
    no_crit_bonus: bool = False,
) -> float:
    """Compute a build-weighted score for armour and jewellery using BuildProfile weights, Keystones & res gaps."""
    w = apply_keystone_weight_adjustments(profile.stat_weights, profile.active_keystones)
    s = item_stats or extract_item_stats(item)
    gaps = profile.res_gaps
    dmg_w, _ = _weapon_damage_type_weights(profile)
    iron_reflexes = has_keystone(profile.active_keystones, "Iron Reflexes")

    def _res_mult(elem: str) -> float:
        base = w.get(f"{elem}_res", 0.65)
        return base * 1.55 if gaps.get(elem, 0) < 0 else base * 0.45

    score = (
        s.max_life * 0.55 * w.get("max_life", 0.8)
        + s.fire_res * 0.75 * _res_mult("fire")
        + s.cold_res * 0.75 * _res_mult("cold")
        + s.lightning_res * 0.75 * _res_mult("lightning")
        + s.chaos_res * 1.05 * _res_mult("chaos")
        + s.movement_speed * 1.6 * w.get("movement_speed", 0.85)
        + s.attack_speed_pct * 1.4 * w.get("attack_speed", 0.8)
        + (s.str_bonus + s.dex_bonus + s.int_bonus) * 0.35
        + s.spirit * 0.55 * w.get("spirit", 0.3)
    )

    if item.defenses and not ignore_defenses:
        if iron_reflexes:
            # Iron Reflexes converts all Evasion Rating 1:1 into Armour
            eff_ar = item.defenses.armour + item.defenses.evasion
            score += eff_ar * 0.035 * w.get("armour", 0.7)
        else:
            score += item.defenses.evasion * 0.04 * w.get("evasion", 0.5)
            score += item.defenses.armour * 0.035 * w.get("armour", 0.4)
        score += item.defenses.energy_shield * 0.06 * w.get("energy_shield", 0.2)

    for mod in item.mods:
        if m := _RE_ELECTROCUTE.search(mod.text):
            score += int(m.group(1)) * 0.45 * w.get("electrocute_buildup", 0.5)
        if m := _RE_SKILL_LEVEL.search(mod.text):
            lvl = int(m.group(1))
            tag = m.group(2).lower()
            if tag in ("melee", "attack"):
                lvl_w = (
                    w.get("melee_skill_levels", 0.0)
                    if (w.get("weapon_pdps", 0.0) > 0 or w.get("melee_skill_levels", 0.0) > 0)
                    else 0.0
                )
            elif tag == "minion":
                lvl_w = w.get("minion_damage", 0.0)
            elif tag == "spell":
                lvl_w = w.get("spell_damage", 0.0)
            elif tag in ("lightning", "fire", "cold", "chaos", "physical"):
                lvl_w = (
                    max(w.get("spell_damage", 0.0), dmg_w.get(tag, 0.0))
                    if (w.get("spell_damage", 0.0) > 0 or dmg_w.get(tag, 0.0) >= 0.5)
                    else 0.0
                )
            else:
                lvl_w = 0.0
            if lvl_w > 0:
                score += lvl * 18.0 * lvl_w
        if m := _RE_FLAT_DMG.search(mod.text):
            avg_flat = (int(m.group(1)) + int(m.group(2))) / 2.0
            elem = m.group(3).lower()
            score += avg_flat * 0.85 * dmg_w.get(elem, 0.35)
        if m := _RE_INC_ELE_DMG.search(mod.text):
            elem = m.group(2).lower()
            score += int(m.group(1)) * 0.40 * dmg_w.get(elem, 0.35)
        if m := _RE_LEECH.search(mod.text):
            pct_leech = float(m.group(1))
            score += (
                min(10.0, pct_leech * 1.4)
                if m.group(2).lower() == "life"
                else min(5.0, pct_leech * 0.8)
            )
        if m := _RE_CRIT_CHANCE.search(mod.text):
            crit_w = w.get("crit_chance", 0.45)
            score += min(12.0, int(m.group(1)) * 0.18 * crit_w)
        if m := _RE_ACCURACY.search(mod.text):
            score += min(8.0, int(m.group(1)) * 0.025)

    extra_weight_map = {
        "life_pct": w.get("max_life", 0.85),
        "skill_speed": max(w.get("attack_speed", 0.7), w.get("cast_speed", 0.0)),
        "max_res": 1.1,
        "extra_gain": max(w.get("weapon_pdps", 0.8), w.get("spell_damage", 0.0)),
        "life_recoup": w.get("max_life", 0.7) * 0.55,
        "life_on_kill": w.get("max_life", 0.6) * 0.35,
        "mana_on_kill": 0.25,
        "life_regen": w.get("max_life", 0.7) * 0.45,
        "mana_regen": w.get("mana", 0.3),
        "block": w.get("armour", 0.4) * 0.6,
        "spell_damage": w.get("spell_damage", 0.0),
        "cast_speed": w.get("cast_speed", 0.0),
        "minion_damage": w.get("minion_damage", 0.0),
        "attack_damage": w.get("weapon_pdps", 0.8) * 0.75,
        "elem_damage": max(dmg_w["lightning"], dmg_w["fire"], dmg_w["cold"]) * 0.65,
        "crit_damage": 0.0 if no_crit_bonus else w.get("crit_damage", 0.40),
        "es_pct": w.get("energy_shield", 0.2),
        "global_def_pct": max(w.get("armour", 0.4), w.get("evasion", 0.4), w.get("energy_shield", 0.2)),
        "armour_to_ele": w.get("armour", 0.45) * 0.9,
    }
    for key, extra_val in s.extra_stats.items():
        norm = STAT_NORMS.get(key)
        ew = extra_weight_map.get(key, 0.0)
        if norm and ew > 0:
            score += 12.0 * ew * (extra_val / norm)

    return round(score, 1)


def _resolve_comparison_slot(
    item: ParsedItem,
    gear: EquippedGearState,
) -> tuple[Optional[str], Optional[EquippedSlotItem]]:
    mapped = map_item_class_to_slot(item.item_class)
    if mapped is None:
        return None, None
    if mapped == "Ring 1":
        r1 = gear.slots.get("Ring 1")
        r2 = gear.slots.get("Ring 2")
        if r1 is None:
            return "Ring 1", None
        if r2 is None:
            return "Ring 2", None
        r1_uniq = r1.item.rarity == ItemRarity.UNIQUE
        r2_uniq = r2.item.rarity == ItemRarity.UNIQUE
        if r1_uniq and not r2_uniq:
            return "Ring 2", r2
        if r2_uniq and not r1_uniq:
            return "Ring 1", r1
        return ("Ring 1", r1) if r1.slot_score <= r2.slot_score else ("Ring 2", r2)
    if mapped == "Charm 1":
        for c_slot in ("Charm 1", "Charm 2", "Charm 3"):
            if c_slot not in gear.slots:
                return c_slot, None
        non_unique = [
            s for s in ("Charm 1", "Charm 2", "Charm 3")
            if gear.slots[s].item.rarity != ItemRarity.UNIQUE
        ]
        pool = non_unique or ["Charm 1", "Charm 2", "Charm 3"]
        weakest = min(pool, key=lambda s: gear.slots[s].slot_score)
        return weakest, gear.slots[weakest]
    return mapped, gear.slots.get(mapped)


def _effective_weapon_dps(item: ParsedItem, profile: BuildProfile) -> float:
    if not item.weapon or item.weapon.total_dps <= 0:
        return 0.0
    w = item.weapon
    dmg_w, _ = _weapon_damage_type_weights(profile)
    other_ele = max(0.0, w.edps - w.lightning_dps)
    other_ele_w = max(dmg_w["fire"], dmg_w["cold"])
    return round(
        w.pdps * dmg_w["physical"]
        + w.lightning_dps * dmg_w["lightning"]
        + other_ele * other_ele_w
        + w.chaos_dps * dmg_w["chaos"],
        1,
    )


def _weapon_preferred_dps_share(item: ParsedItem, profile: BuildProfile) -> Optional[float]:
    """Return fraction [0..1] of weapon DPS matching the build's preferred damage types, or None if generic."""
    if not item.weapon or item.weapon.total_dps <= 0:
        return None
    _, preferred = _weapon_damage_type_weights(profile)
    if not preferred:
        return None
    w = item.weapon
    other_ele = max(0.0, w.edps - w.lightning_dps)
    matched = 0.0
    if "physical" in preferred:
        matched += w.pdps
    if "lightning" in preferred:
        matched += w.lightning_dps
    if "fire" in preferred or "cold" in preferred:
        matched += other_ele
    if "chaos" in preferred:
        matched += w.chaos_dps
    return matched / w.total_dps


def _weapon_relevant_skill_levels(item: ParsedItem) -> int:
    """Count relevant +X to Level of Skills on a weapon (Melee/Attack/Projectile/Spell/Element)."""
    cls_low = item.item_class.lower()
    is_caster = is_caster_weapon(cls_low)
    is_ranged = any(k in cls_low for k in ("bow", "crossbow"))
    total = 0
    for mod in item.mods:
        if m := _RE_SKILL_LEVEL.search(mod.text):
            lvl = int(m.group(1))
            tag = m.group(2).lower()
            if is_caster and tag in ("spell", "minion", "lightning", "fire", "cold", "chaos", "physical"):
                total += lvl
            elif is_ranged and tag in ("projectile", "attack"):
                total += lvl
            elif not is_caster and not is_ranged and tag in ("melee", "attack", "physical"):
                total += lvl
    return total


def _find_matching_equipped_slot(
    item: ParsedItem,
    gear: EquippedGearState,
) -> Optional[tuple[str, EquippedSlotItem]]:
    name_low = item.name.strip().lower()
    base_low = item.base_type.strip().lower()
    for slot, eq in gear.slots.items():
        if eq.item.item_hash == item.item_hash:
            return slot, eq
        if (
            name_low
            and base_low
            and name_low != base_low
            and eq.item.name.strip().lower() == name_low
            and eq.item.base_type.strip().lower() == base_low
        ):
            return slot, eq
    return None


def _build_stat_deltas(
    item: ParsedItem,
    equipped: EquippedSlotItem,
    cand_stats: ExtractedItemStats,
) -> list[str]:
    """Compute concise human-readable stat deltas (candidate - equipped)."""
    deltas: list[str] = []
    if item.weapon and item.weapon.total_dps > 0 and equipped.item.weapon and equipped.item.weapon.total_dps > 0:
        d_tot = item.weapon.total_dps - equipped.item.weapon.total_dps
        pct = int(round((d_tot / equipped.item.weapon.total_dps) * 100))
        deltas.append(f"DPS {d_tot:+.1f} ({pct:+d}%)")
        d_p = item.weapon.pdps - equipped.item.weapon.pdps
        if abs(d_p) >= 2.0:
            deltas.append(f"pDPS {d_p:+.1f}")
        d_e = item.weapon.edps - equipped.item.weapon.edps
        if abs(d_e) >= 2.0:
            deltas.append(f"eDPS {d_e:+.1f}")

    c = cand_stats
    e = equipped.stats
    pairs = [
        ("Life", c.max_life - e.max_life, ""),
        ("Fire", c.fire_res - e.fire_res, "%"),
        ("Cold", c.cold_res - e.cold_res, "%"),
        ("Light", c.lightning_res - e.lightning_res, "%"),
        ("Chaos", c.chaos_res - e.chaos_res, "%"),
        ("MS", c.movement_speed - e.movement_speed, "%"),
        ("Str", c.str_bonus - e.str_bonus, ""),
        ("Dex", c.dex_bonus - e.dex_bonus, ""),
        ("Int", c.int_bonus - e.int_bonus, ""),
    ]
    for label, diff, unit in pairs:
        if diff != 0:
            deltas.append(f"{label} {diff:+d}{unit}")
    return deltas[:6]


def _compute_rune_potential(
    item: ParsedItem,
    cand_score: float,
    eq_score: float,
    profile: BuildProfile,
) -> Optional[str]:
    """Project whether filling empty Rune socket(s) turns a near-upgrade armour piece into an upgrade."""
    empty_sockets = max(0, item.sockets - len(item.rune_mods))
    if empty_sockets <= 0 or item.is_bejewelled or not is_socketable_armour(item.item_class):
        return None

    rune_name = recommend_best_rune(item.item_class, profile.res_gaps)
    worst_res = min(("fire", "cold", "lightning"), key=lambda e: profile.res_gaps.get(e, 0))
    if profile.res_gaps.get(worst_res, 0) < 0:
        res_w = profile.stat_weights.get(f"{worst_res}_res", 0.7) * 1.55
        per_socket_gain = 12.0 * 0.75 * res_w
    else:
        per_socket_gain = 8.0

    projected_score = cand_score + per_socket_gain * empty_sockets
    if eq_score > 0 and cand_score < eq_score * 1.15 and projected_score >= eq_score * 1.05:
        proj_pct = int(round((projected_score / max(15.0, eq_score) - 1.0) * 100))
        return f"With {empty_sockets}x {rune_name}: becomes an UPGRADE ({proj_pct:+d}%)"
    # Good base armour with empty sockets that reaches near-parity (>=92%) after runing
    if eq_score > 0 and cand_score >= 20.0 and projected_score >= eq_score * 0.92:
        proj_pct = int(round((projected_score / max(15.0, eq_score) - 1.0) * 100))
        return f"With {empty_sockets}x {rune_name}: reaches ~{proj_pct:+d}% vs equipped (worth keeping)"
    return None


def _check_incompatible_class(
    item: ParsedItem,
    profile: BuildProfile,
    gear: EquippedGearState,
    stage: str,
    trade_signals: list[str],
) -> Optional[LocalDecision]:
    rejected_lower = {c.lower() for c in profile.weapon_constraints.rejected_classes}
    allowed_lower = {c.lower() for c in profile.weapon_constraints.allowed_classes}
    cls_low = item.item_class.lower()

    w1_eq = gear.slots.get("Weapon 1")
    w1_cls = w1_eq.item.item_class.lower() if w1_eq else ""
    martial_mismatch = (
        bool(w1_cls)
        and is_weapon_class(cls_low)
        and is_weapon_class(w1_cls)
        and cls_low != w1_cls
        and not (is_caster_weapon(cls_low) and is_caster_weapon(w1_cls))
    )
    offhand_mismatch = (
        bool(w1_cls)
        and is_offhand_class(cls_low)
        and is_two_handed_weapon(w1_cls)
        and not (w1_cls in ("bows", "bow") and cls_low in ("quivers", "quiver"))
    )

    is_incompatible = (
        cls_low in rejected_lower
        or (bool(allowed_lower) and is_weapon_class(cls_low) and cls_low not in allowed_lower)
        or martial_mismatch
        or offhand_mismatch
    )
    if not is_incompatible:
        return None

    if offhand_mismatch and w1_eq is not None:
        prefix = f"Off-hand ({item.item_class}) cannot be equipped with your {w1_eq.item.item_class}."
    elif martial_mismatch and w1_eq is not None:
        prefix = f"Wrong weapon type ({item.item_class}) — your build uses {w1_eq.item.item_class}."
    else:
        prefix = f"Incompatible class ({item.item_class}) for your build."

    if trade_signals:
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.TRADE,
                summary=f"{prefix} Has trade signals ({', '.join(trade_signals)}).",
                trade_hint=", ".join(trade_signals),
                source="local",
                tokens_used=0,
            ),
            needs_ai=True,
            trade_signals=trade_signals,
        )
    disp_verdict, disp_reason = pick_disposal_verdict(item, stage)
    return LocalDecision(
        result=EvalResult(
            verdict=disp_verdict,
            summary=f"{prefix} {disp_reason}",
            source="local",
            tokens_used=0,
        ),
        needs_ai=False,
    )


def _compare_weapon(
    item: ParsedItem,
    equipped: EquippedSlotItem,
    profile: BuildProfile,
    stage: str,
    deltas: list[str],
    magic_craft: Optional[LocalDecision],
    trade_signals: list[str],
) -> LocalDecision:
    assert item.weapon is not None
    cand_dps = _effective_weapon_dps(item, profile)
    eq_dps = _effective_weapon_dps(equipped.item, profile)

    if eq_dps <= 0:
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.INFO,
                comparison_badge=f"WEAPON DPS: {item.weapon.total_dps:.1f} (Sync Weapon 1 first)",
                summary=(
                    f"Cannot compare DPS yet — your equipped {equipped.item.name} was imported from PoB2 without DPS numbers. "
                    "Hover your equipped weapon in-game and press F5 once to sync its real DPS!"
                ),
                source="local",
                score=cand_dps,
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot="Weapon 1",
        )

    wpn_up_ratio = 1.10 if stage == "early_campaign" else (1.12 if stage == "late_campaign" else 1.15)
    wpn_down_ratio = 0.80
    ratio = cand_dps / eq_dps
    pct = int(round((ratio - 1.0) * 100))
    pref_share = _weapon_preferred_dps_share(item, profile)
    off_type_dps = pref_share is not None and pref_share < 0.30

    if ratio >= wpn_up_ratio:
        if off_type_dps:
            return LocalDecision(
                result=EvalResult(
                    verdict=Verdict.SIDEGRADE,
                    comparison_badge=f"OFF-TYPE DPS ({pct:+d}% vs {equipped.item.name})",
                    stat_deltas=deltas,
                    summary=f"Higher raw DPS (+{pct}%), but most damage is outside your build's preferred damage types — escalating to AI.",
                    source="local",
                    score=cand_dps,
                    tokens_used=0,
                ),
                needs_ai=True,
                target_slot="Weapon 1",
                trade_signals=trade_signals,
            )
        if equipped.item.rarity == ItemRarity.UNIQUE:
            return LocalDecision(
                result=EvalResult(
                    verdict=Verdict.SIDEGRADE,
                    comparison_badge=f"vs Unique {equipped.item.name} ({pct:+d}% DPS)",
                    stat_deltas=deltas,
                    summary=f"Higher raw DPS (+{pct}%) than your Unique {equipped.item.name} — escalating to AI to weigh unique weapon mechanics.",
                    source="local",
                    score=cand_dps,
                    tokens_used=0,
                ),
                needs_ai=True,
                target_slot="Weapon 1",
                trade_signals=trade_signals,
            )
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.EQUIP,
                comparison_badge=f"UPGRADE ({pct:+d}% vs {equipped.item.name})",
                stat_deltas=deltas,
                summary=f"Clear weapon upgrade (+{pct}% effective DPS).",
                source="local",
                score=cand_dps,
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot="Weapon 1",
        )

    if magic_craft is not None:
        magic_craft.result.stat_deltas = deltas
        return magic_craft

    # Factor in relevant +Skill Levels and empty Rune sockets before auto-discarding
    skill_lvls = _weapon_relevant_skill_levels(item)
    mod_adjusted_dps = cand_dps * (1.0 + 0.08 * skill_lvls)
    empty_sockets = 0 if item.is_bejewelled else max(0, item.sockets - len(item.rune_mods))
    rune_gain = empty_sockets * max(item.weapon.pdps * 0.16, 14.0) if empty_sockets > 0 else 0.0
    projected_dps = mod_adjusted_dps + rune_gain

    if empty_sockets > 0 and projected_dps >= eq_dps * 0.90 and not off_type_dps:
        proj_pct = int(round((projected_dps / eq_dps - 1.0) * 100))
        note = f"With {empty_sockets}x Iron/Storm Rune: projected ~{projected_dps:.0f} eff. DPS ({proj_pct:+d}%)"
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.SIDEGRADE,
                comparison_badge=f"RUNE POTENTIAL ({pct:+d}% base vs {equipped.item.name})",
                stat_deltas=deltas,
                potential_note=note,
                summary=(
                    f"Base DPS is {pct:+d}% vs {equipped.item.name}, but {empty_sockets} empty Rune socket(s)"
                    + (f" and +{skill_lvls} Skill Levels" if skill_lvls > 0 else "")
                    + " give it strong upgrade potential."
                ),
                source="local",
                score=cand_dps,
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot="Weapon 1",
        )

    if skill_lvls >= 2 and mod_adjusted_dps >= eq_dps * 0.85:
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.SIDEGRADE,
                comparison_badge=f"SKILL LVL TRADE-OFF ({pct:+d}% DPS, +{skill_lvls} Skills)",
                stat_deltas=deltas,
                summary=f"Lower sheet DPS ({pct:+d}%), but +{skill_lvls} relevant Skill Levels may compensate — escalating to AI.",
                trade_hint=", ".join(trade_signals) if trade_signals else None,
                source="local",
                score=cand_dps,
                tokens_used=0,
            ),
            needs_ai=True,
            target_slot="Weapon 1",
            trade_signals=trade_signals,
        )

    if ratio <= wpn_down_ratio and not trade_signals:
        disp_verdict, disp_reason = pick_disposal_verdict(item, stage)
        return LocalDecision(
            result=EvalResult(
                verdict=disp_verdict,
                comparison_badge=f"DOWNGRADE ({pct:+d}% vs {equipped.item.name})",
                stat_deltas=deltas,
                summary=f"DPS downgrade ({pct:+d}% vs {equipped.item.name}). {disp_reason}",
                source="local",
                score=cand_dps,
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot="Weapon 1",
        )

    wpn_label = "UPGRADE?" if pct >= 10 else ("DOWNGRADE" if pct <= -15 else "SIDEGRADE")
    disp_verdict, _ = pick_disposal_verdict(item, stage)
    return LocalDecision(
        result=EvalResult(
            verdict=disp_verdict if pct <= -15 and not trade_signals else Verdict.SIDEGRADE,
            comparison_badge=f"{wpn_label} ({pct:+d}% vs {equipped.item.name})",
            stat_deltas=deltas,
            summary="Close weapon comparison or mod trade-off — escalating to AI.",
            trade_hint=", ".join(trade_signals) if trade_signals else None,
            source="local",
            score=cand_dps,
            tokens_used=0,
        ),
        needs_ai=True,
        target_slot="Weapon 1",
        trade_signals=trade_signals,
    )


def _slot_target_affixes(
    blueprint: Optional[BuildBlueprint], target_slot: Optional[str]
) -> list[str]:
    if blueprint is None or not target_slot:
        return []
    targets = blueprint.slot_targets.get(target_slot)
    if not targets and target_slot.startswith("Ring"):
        targets = (
            blueprint.slot_targets.get("Ring")
            or blueprint.slot_targets.get("Ring 1")
            or blueprint.slot_targets.get("Rings")
        )
    return list(targets or [])


def _mod_matches_target(item: ParsedItem, target_text: str) -> bool:
    """Check if an item's mods or base stats satisfy a Blueprint slot target keyword."""
    tgt = target_text.strip().lower()
    if not tgt:
        return False
    blob_parts = [m.text.lower() for m in item.mods]
    if item.defenses:
        if item.defenses.armour > 0:
            blob_parts.append("armour armor")
        if item.defenses.evasion > 0:
            blob_parts.append("evasion")
        if item.defenses.energy_shield > 0:
            blob_parts.append("energy shield")
        if item.defenses.spirit > 0:
            blob_parts.append("spirit")
    blob = " ".join(blob_parts)
    if "elemental resistance" in tgt or "all res" in tgt:
        return any(k in blob for k in ("fire resistance", "cold resistance", "lightning resistance", "elemental resistances"))
    if "maximum life" in tgt or tgt == "life":
        return "to maximum life" in blob
    if "movement speed" in tgt:
        return "movement speed" in blob
    if "attack speed" in tgt:
        return "attack speed" in blob
    if "cast speed" in tgt:
        return "cast speed" in blob
    if "attribute" in tgt:
        return any(k in blob for k in ("to strength", "to dexterity", "to intelligence", "all attributes"))
    # Generic token match for significant words (len >= 4)
    tokens = [w for w in re.split(r"[^a-z0-9]+", tgt) if len(w) >= 4]
    return bool(tokens) and all(w in blob for w in tokens[:2])


def _item_build_fit_score(
    item: ParsedItem,
    stats: ExtractedItemStats,
    profile: BuildProfile,
    target_slot: Optional[str],
    blueprint: Optional[BuildBlueprint],
) -> tuple[float, list[str]]:
    """Score a single item strictly against target build criteria, gaps, keystones, and slot goals."""
    w = apply_keystone_weight_adjustments(profile.stat_weights, profile.active_keystones)
    ci_active = has_keystone(profile.active_keystones, "Chaos Inoculation")
    ir_active = has_keystone(profile.active_keystones, "Iron Reflexes")

    score = 0.0
    reasons: list[tuple[float, str]] = []

    if not ci_active and stats.max_life > 0:
        pts = stats.max_life * 0.40 * w.get("life", 1.0)
        score += pts
        if stats.max_life >= 35:
            reasons.append((pts, "+Life"))

    # Uncapped resistance gaps get a strong build-target bonus; already-capped resistances get reduced weight
    for elem, val, lbl in (
        ("fire", stats.fire_res, "Fire Res"),
        ("cold", stats.cold_res, "Cold Res"),
        ("lightning", stats.lightning_res, "Light Res"),
    ):
        if val <= 0:
            continue
        gap = profile.res_gaps.get(elem, 0)
        if gap < 0:
            # Uncapped: strongly prioritize filling the gap
            pts = val * 1.45 * max(0.8, w.get(f"{elem}_res", 0.7))
            score += pts
            reasons.append((pts, f"+{lbl} (gap)"))
        else:
            # Already capped: minor overflow value only
            pts = val * 0.20
            score += pts

    if not ci_active and stats.chaos_res > 0:
        gap = profile.res_gaps.get("chaos", 0)
        pts = stats.chaos_res * (0.95 if gap < 0 else 0.25) * w.get("chaos_res", 0.4)
        score += pts
        if gap < 0 and stats.chaos_res >= 12:
            reasons.append((pts, "+Chaos Res"))

    # Tight attribute margins
    for a_key, val, lbl in (
        ("str", stats.str_bonus, "Str"),
        ("dex", stats.dex_bonus, "Dex"),
        ("int", stats.int_bonus, "Int"),
    ):
        if val <= 0:
            continue
        margin = profile.attr_margins.get(a_key, 0)
        if margin <= 10:
            pts = val * 0.55
            score += pts
            reasons.append((pts, f"+{lbl} margin"))
        else:
            score += val * 0.12

    if target_slot == "Boots" and stats.movement_speed > 0:
        pts = stats.movement_speed * 2.2
        score += pts
        reasons.append((pts, f"+{stats.movement_speed}% MS"))

    if item.defenses:
        arm = item.defenses.armour + (item.defenses.evasion if ir_active else 0)
        ev = 0 if ir_active else item.defenses.evasion
        es = item.defenses.energy_shield
        def_pts = (
            arm * 0.06 * w.get("armour", 0.5)
            + ev * 0.06 * w.get("evasion", 0.5)
            + es * 0.08 * w.get("energy_shield", 0.5)
        )
        score += def_pts
        if def_pts >= 8.0:
            if ir_active and item.defenses.evasion > 0:
                reasons.append((def_pts, "Armour/EV w/ Iron Reflexes"))
            elif es > arm and es > ev:
                reasons.append((def_pts, "ES base"))
            elif arm >= ev:
                reasons.append((def_pts, "Armour base"))
            else:
                reasons.append((def_pts, "Evasion base"))

    # Allowed weapon class alignment
    if target_slot == "Weapon 1" and profile.weapon_constraints.allowed_classes:
        allowed_low = {c.lower() for c in profile.weapon_constraints.allowed_classes}
        if item.item_class.lower() in allowed_low:
            score += 12.0
            reasons.append((12.0, f"{item.item_class} match"))

    # Blueprint slot target affix matches
    targets = _slot_target_affixes(blueprint, target_slot)
    for tgt in targets[:5]:
        if _mod_matches_target(item, tgt):
            pts = 14.0
            score += pts
            short = tgt if len(tgt) <= 22 else tgt[:21] + "…"
            reasons.append((pts, f"Goal: {short}"))

    reasons.sort(key=lambda pair: pair[0], reverse=True)
    unique_labels: list[str] = []
    for _pts, label in reasons:
        if label not in unique_labels:
            unique_labels.append(label)
        if len(unique_labels) >= 3:
            break
    return score, unique_labels


def compute_build_fit(
    item: ParsedItem,
    equipped: EquippedSlotItem,
    cand_stats: ExtractedItemStats,
    profile: BuildProfile,
    target_slot: Optional[str],
    blueprint: Optional[BuildBlueprint] = None,
) -> tuple[int, list[str]]:
    """Compute dedicated vs_build_pct and top 2-3 build-alignment reasons."""
    cand_fit, cand_reasons = _item_build_fit_score(item, cand_stats, profile, target_slot, blueprint)
    eq_fit, _eq_reasons = _item_build_fit_score(
        equipped.item, equipped.stats, profile, target_slot, blueprint
    )
    denom = max(20.0, eq_fit)
    pct = int(round(((cand_fit - eq_fit) / denom) * 100))
    return pct, cand_reasons


def evaluate_locally(
    item: ParsedItem,
    profile: Optional[BuildProfile],
    gear: EquippedGearState,
    blueprint: Optional[BuildBlueprint] = None,
) -> LocalDecision:
    """Tier 1 deterministic orchestrator (single stats extraction pass, <1ms, 0 tokens)."""
    equipped_match = _find_matching_equipped_slot(item, gear)
    if equipped_match is not None:
        slot_name, eq_obj = equipped_match
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.EQUIPPED,
                comparison_badge=f"Equipped in {slot_name} (Score {eq_obj.slot_score:.0f})",
                summary=f"This is your currently equipped {slot_name}. Inspect affix tiers above.",
                source="local",
                score=eq_obj.slot_score,
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot=slot_name,
        )

    if item.unidentified:
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.INFO,
                summary="Item is Unidentified — identify it first to evaluate modifiers.",
                source="local",
                tokens_used=0,
            ),
            needs_ai=False,
        )

    if item.rarity in (ItemRarity.CURRENCY, ItemRarity.GEM, ItemRarity.QUEST):
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.INFO,
                summary=f"{item.rarity.value} item — not evaluated as equippable gear.",
                source="local",
                tokens_used=0,
            ),
            needs_ai=False,
        )

    if (chance_dec := check_normal_chance_base(item)) is not None:
        return chance_dec

    # Single stats extraction pass reused across all downstream helpers
    cand_stats = extract_item_stats(item)
    trade_signals = detect_offmeta_trade_signals(item, item_stats=cand_stats)

    if profile is None:
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.INFO,
                summary="No build profile synced yet. Import your build in My Gear to enable scoring.",
                trade_hint=", ".join(trade_signals) if trade_signals else None,
                source="local",
                tokens_used=0,
            ),
            needs_ai=False,
            trade_signals=trade_signals,
        )

    stage = get_progression_stage(profile.character.level)

    if (incompat := _check_incompatible_class(item, profile, gear, stage, trade_signals)) is not None:
        return incompat

    target_slot, equipped = _resolve_comparison_slot(item, gear)
    if target_slot is None:
        if trade_signals:
            return LocalDecision(
                result=EvalResult(
                    verdict=Verdict.TRADE,
                    summary=f"Non-gear item with notable signals ({', '.join(trade_signals)}).",
                    trade_hint=", ".join(trade_signals),
                    source="local",
                    tokens_used=0,
                ),
                needs_ai=True,
                trade_signals=trade_signals,
            )
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.INFO,
                summary=f"{item.item_class} — non-equippable gear slot.",
                source="local",
                tokens_used=0,
            ),
            needs_ai=False,
        )

    if equipped is None:
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.EQUIP,
                summary=f"{target_slot} is currently empty — equip immediately or press F6 to track.",
                source="local",
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot=target_slot,
        )

    if item.rarity == ItemRarity.UNIQUE:
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.TRADE,
                summary="Unique item — check build synergy & trade price before disenchanting for Chance Shards.",
                trade_hint="Check market price first",
                source="local",
                tokens_used=0,
            ),
            needs_ai=True,
            target_slot=target_slot,
            trade_signals=trade_signals,
        )

    magic_craft = evaluate_magic_craft_potential(item, profile, target_slot, stage, item_stats=cand_stats)
    deltas = _build_stat_deltas(item, equipped, cand_stats)

    if target_slot == "Weapon 1" and not is_caster_weapon(item.item_class) and item.weapon and item.weapon.total_dps > 0:
        wpn_dec = _compare_weapon(item, equipped, profile, stage, deltas, magic_craft, trade_signals)
        eq_dps = _effective_weapon_dps(equipped.item, profile)
        if eq_dps > 0:
            cand_dps = _effective_weapon_dps(item, profile)
            wpn_dec.result.vs_equip_pct = int(round((cand_dps / eq_dps - 1.0) * 100))
            build_pct, build_reasons = compute_build_fit(
                item, equipped, cand_stats, profile, target_slot, blueprint
            )
            wpn_dec.result.vs_build_pct = build_pct
            wpn_dec.result.build_fit_reasons = build_reasons
        return wpn_dec

    if target_slot in ("Life Flask", "Mana Flask", "Charm 1", "Charm 2", "Charm 3"):
        return compare_flask_or_charm(item, gear, target_slot, equipped, stage, trade_signals)

    # Armour & Jewellery weighted comparison
    # If equipped item was imported from PoB2 without defense totals, compare without defense bias
    ignore_defs = equipped.item.defenses is None
    no_crit_bonus = _gear_has_no_crit_bonus(gear)
    cand_score = score_non_weapon_item(
        item, profile, item_stats=cand_stats, ignore_defenses=ignore_defs, no_crit_bonus=no_crit_bonus
    )
    eq_score = score_non_weapon_item(
        equipped.item, profile, item_stats=equipped.stats, ignore_defenses=ignore_defs, no_crit_bonus=no_crit_bonus
    )
    slot_tag = f"{target_slot}: {equipped.item.name}" if target_slot in ("Ring 1", "Ring 2") else equipped.item.name

    if equipped.item.rarity == ItemRarity.UNIQUE:
        min_vs_unique = 25.0 if stage == "early_campaign" else (36.0 if stage == "late_campaign" else 50.0)
        if magic_craft is not None:
            magic_craft.result.stat_deltas = deltas
            return magic_craft
        if cand_score < min_vs_unique and not trade_signals:
            disp_verdict, disp_reason = pick_disposal_verdict(item, stage)
            return LocalDecision(
                result=EvalResult(
                    verdict=disp_verdict,
                    comparison_badge=f"WEAKER vs Unique {slot_tag}",
                    stat_deltas=deltas,
                    summary=f"Too weak to justify replacing your Unique {equipped.item.name}. {disp_reason}",
                    source="local",
                    score=cand_score,
                    tokens_used=0,
                ),
                needs_ai=False,
                target_slot=target_slot,
            )
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.SIDEGRADE,
                comparison_badge=f"vs Unique {slot_tag}",
                stat_deltas=deltas,
                summary=f"Strong candidate against your Unique {equipped.item.name} — escalating to AI to weigh its unique mechanics.",
                trade_hint=", ".join(trade_signals) if trade_signals else None,
                source="local",
                score=cand_score,
                tokens_used=0,
            ),
            needs_ai=True,
            target_slot=target_slot,
            trade_signals=trade_signals,
        )

    eq_stats = equipped.stats
    breaks_res = any(
        (
            profile.res_totals.get(k, 0) >= profile.res_caps.get(k, 75)
            and (profile.res_totals.get(k, 0) - ev + cv) < profile.res_caps.get(k, 75)
        )
        or (
            profile.res_totals.get(k, 0) < profile.res_caps.get(k, 75)
            and (cv - ev) <= -20
        )
        for k, cv, ev in (
            ("fire", cand_stats.fire_res, eq_stats.fire_res),
            ("cold", cand_stats.cold_res, eq_stats.cold_res),
            ("lightning", cand_stats.lightning_res, eq_stats.lightning_res),
        )
    )
    breaks_ms = (
        target_slot == "Boots"
        and eq_stats.movement_speed > 0
        and cand_stats.movement_speed < eq_stats.movement_speed - 5
    )
    breaks_life = (cand_stats.max_life - eq_stats.max_life) <= -45

    denom = max(15.0, eq_score)
    ratio = cand_score / denom
    pct = int(round((ratio - 1.0) * 100))
    vs_build_pct, build_fit_reasons = compute_build_fit(
        item, equipped, cand_stats, profile, target_slot, blueprint
    )

    def _with_dual(dec: LocalDecision) -> LocalDecision:
        dec.result.vs_equip_pct = pct
        dec.result.vs_build_pct = vs_build_pct
        dec.result.build_fit_reasons = build_fit_reasons
        return dec

    # Fail-safe guardrail ("Never Silent Zero")
    if (
        eq_score <= 0
        and equipped.item.rarity in (ItemRarity.MAGIC, ItemRarity.RARE, ItemRarity.UNIQUE)
        and len(equipped.item.mods) >= 2
    ):
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.SIDEGRADE,
                comparison_badge=f"COMPARE vs {slot_tag}",
                stat_deltas=deltas,
                summary=f"Equipped {equipped.item.name} has unscored modifiers — escalating to AI for safe comparison.",
                trade_hint=", ".join(trade_signals) if trade_signals else None,
                source="local",
                score=cand_score,
                tokens_used=0,
            ),
            needs_ai=True,
            target_slot=target_slot,
            trade_signals=trade_signals,
        )

    armour_up_ratio = 1.15 if stage == "early_campaign" else (1.18 if stage == "late_campaign" else 1.22)
    min_abs_gain = 10.0 if stage == "early_campaign" else (12.0 if stage == "late_campaign" else 16.0)

    if ratio >= armour_up_ratio and (cand_score - eq_score) >= min_abs_gain and not breaks_res and not breaks_ms and not breaks_life:
        return _with_dual(LocalDecision(
            result=EvalResult(
                verdict=Verdict.EQUIP,
                comparison_badge=f"UPGRADE ({pct:+d}% vs {slot_tag})",
                stat_deltas=deltas,
                summary=f"Safe mathematical upgrade over {slot_tag} ({pct:+d}% build score, preserves res, life & MS).",
                source="local",
                score=cand_score,
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot=target_slot,
        ))

    if magic_craft is not None:
        magic_craft.result.stat_deltas = deltas
        return _with_dual(magic_craft)

    potential_note = _compute_rune_potential(item, cand_score, eq_score, profile)
    if potential_note is not None and not breaks_res:
        return _with_dual(LocalDecision(
            result=EvalResult(
                verdict=Verdict.SIDEGRADE,
                comparison_badge=f"RUNE POTENTIAL ({pct:+d}% base vs {slot_tag})",
                stat_deltas=deltas,
                potential_note=potential_note,
                summary=f"Currently {pct:+d}% vs {slot_tag}, but empty Rune socket(s) can turn it into an upgrade.",
                source="local",
                score=cand_score,
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot=target_slot,
        ))

    strong_def_life = _has_strong_defense_and_life_upgrade(item, equipped, cand_stats, profile)

    if cand_score <= eq_score * 0.75 and not trade_signals and not strong_def_life:
        disp_verdict, disp_reason = pick_disposal_verdict(item, stage)
        return _with_dual(LocalDecision(
            result=EvalResult(
                verdict=disp_verdict,
                comparison_badge=f"DOWNGRADE ({pct:+d}% vs {slot_tag})",
                stat_deltas=deltas,
                summary=f"Weaker than {slot_tag}. {disp_reason}",
                source="local",
                score=cand_score,
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot=target_slot,
        ))

    label = "UPGRADE?" if pct >= 10 else ("DOWNGRADE?" if pct <= -10 else "SIDEGRADE")
    if strong_def_life and cand_score <= eq_score * 0.75:
        summary_txt = (
            f"Strong primary defense & +{cand_stats.max_life - eq_stats.max_life} Life upgrade vs {slot_tag}, "
            "but loses resistances — escalating trade-off to AI."
        )
    else:
        summary_txt = f"Compared against {slot_tag} — escalating trade-off to AI."
    return _with_dual(LocalDecision(
        result=EvalResult(
            verdict=Verdict.SIDEGRADE,
            comparison_badge=f"{label} ({pct:+d}% vs {slot_tag})",
            stat_deltas=deltas,
            potential_note=potential_note,
            summary=summary_txt,
            trade_hint=", ".join(trade_signals) if trade_signals else None,
            source="local",
            score=cand_score,
            tokens_used=0,
        ),
        needs_ai=True,
        target_slot=target_slot,
        trade_signals=trade_signals,
    ))
