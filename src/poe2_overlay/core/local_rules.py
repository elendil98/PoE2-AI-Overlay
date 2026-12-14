"""Tier 1: Fast deterministic local rules, weighted scoring, and off-meta trade heuristics (<1ms, 0 tokens)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

from poe2_overlay.config import DATA_DIR

from poe2_overlay.core.models import (
    BuildProfile,
    EquippedGearState,
    EquippedSlotItem,
    EvalResult,
    ItemRarity,
    ParsedItem,
    Verdict,
)
from poe2_overlay.core.stat_extractor import (
    STAT_NORMS,
    extract_item_stats,
    is_offhand_class,
    is_two_handed_weapon,
    is_weapon_class,
    map_item_class_to_slot,
)

_RE_SKILL_LEVEL = re.compile(
    r"\+(\d+)\s+to\s+Level\s+of\s+all\s+(Minion|Spell|Lightning|Fire|Cold|Physical|Chaos|Projectile|Melee|Attack|Mark|Trap)(?:\s+Spell)?\s+Skills",
    re.IGNORECASE,
)
_RE_RARITY_MOD = re.compile(r"(\d+)%\s+increased\s+Rarity\s+of\s+Items\s+found", re.IGNORECASE)
_RE_ELECTROCUTE = re.compile(r"(\d+)%\s+increased\s+Electrocute", re.IGNORECASE)
_RE_MELEE_LVL = re.compile(r"\+(\d+)\s+to\s+Level\s+of\s+all\s+Melee\s+Skills", re.IGNORECASE)
_RE_INC_PHYS = re.compile(r"(\d+)%\s+increased\s+Physical\s+Damage", re.IGNORECASE)
_RE_FLAT_DMG = re.compile(r"Adds\s+(\d+)\s+to\s+(\d+)\s+(Physical|Lightning|Fire|Cold)\s+Damage", re.IGNORECASE)
_RE_INC_ELE_DMG = re.compile(r"(\d+)%\s+increased\s+(Lightning|Elemental|Fire|Cold)\s+Damage", re.IGNORECASE)
_RE_LEECH = re.compile(r"Leech\s+(\d+(?:\.\d+)?)%\s+of\s+Physical\s+Attack\s+Damage\s+as\s+(Life|Mana)", re.IGNORECASE)
_RE_CRIT = re.compile(r"(\d+)%\s+increased\s+Critical\s+(Hit|Strike)\s+Chance|\+(\d+)%\s+to\s+Critical\s+Damage\s+Bonus", re.IGNORECASE)
_RE_ACCURACY = re.compile(r"\+(\d+)\s+to\s+Accuracy\s+Rating", re.IGNORECASE)


@lru_cache(maxsize=1)
def _load_chance_bases() -> dict[str, dict[str, str]]:
    """Load curated PoE 2 Normal (White) Orb of Chance chase bases from data/chance_bases.json."""
    path = DATA_DIR / "chance_bases.json"
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {k.strip().lower(): v for k, v in raw.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


def check_normal_chance_base(item: ParsedItem) -> Optional[LocalDecision]:
    """Flag Normal (White) non-corrupted chase bases for Orb of Chance / bulk market sale (0 tokens)."""
    if item.rarity != ItemRarity.NORMAL or item.corrupted:
        return None
    base_key = (item.base_type or "").strip().lower()
    if not base_key:
        return None
    entry = _load_chance_bases().get(base_key)
    if not entry:
        return None
    target = entry.get("target", "Chase Unique")
    note = entry.get("note", "Keep to use an Orb of Chance or sell white on the trade market.")
    return LocalDecision(
        result=EvalResult(
            verdict=Verdict.TRADE,
            comparison_badge=f"CHANCE ORB BASE → {target}",
            summary=note,
            trade_hint=f"Orb of Chance ({target}) / Bulk White Trade",
            source="local",
            tokens_used=0,
        ),
        needs_ai=False,
    )


def get_progression_stage(level: int) -> str:
    """Classify character progression stage for adaptive upgrade & salvage thresholds."""
    if level <= 45:
        return "early_campaign"
    if level <= 64:
        return "late_campaign"
    return "endgame"


def pick_disposal_verdict(item: ParsedItem, stage: str = "early_campaign") -> tuple[Verdict, str]:
    """Deterministic PoE 2 disposal router (0 tokens): Salvage > Disenchant > Sell (Gold)."""
    if item.sockets >= 1:
        plural = "s" if item.sockets > 1 else ""
        return (
            Verdict.SALVAGE,
            f"Salvage at Bench for Artificer's Shards ({item.sockets} socket{plural}).",
        )

    qual_min = 1 if stage == "early_campaign" else (5 if stage == "late_campaign" else 10)
    if item.quality >= qual_min:
        return (
            Verdict.SALVAGE,
            f"Salvage at Bench for quality currency (+{item.quality}% Quality).",
        )

    if item.rarity == ItemRarity.RARE:
        return (
            Verdict.DISENCHANT,
            "Disenchant at vendor for Regal Shards (or sell if short on Gold).",
        )
    if item.rarity == ItemRarity.UNIQUE:
        return (
            Verdict.DISENCHANT,
            "Check trade price first — if low-value, disenchant for Chance Shards.",
        )
    return (Verdict.SELL, "Sell to vendor for Gold.")


def evaluate_magic_craft_potential(
    item: ParsedItem,
    profile: BuildProfile,
    target_slot: str,
    stage: str,
) -> Optional[LocalDecision]:
    """Detect Magic (Blue) items worth upgrading with Augmentation / Regal Orbs (0 tokens)."""
    if item.rarity != ItemRarity.MAGIC or item.corrupted or item.unidentified:
        return None

    char_lvl = profile.character.level
    if item.item_level > 0 and char_lvl >= 15 and item.item_level < max(1, char_lvl - 14):
        return None

    stats = extract_item_stats(item)
    reasons: list[str] = []
    is_endgame = stage == "endgame"

    # Check high-tier affixes (T1-T3) directly if PoE 2 advanced tier data is present
    top_tiers = [m for m in item.mods if m.tier is not None and m.tier <= 3]
    if top_tiers:
        reasons.append(f"T{top_tiers[0].tier} roll")

    if target_slot == "Weapon 1":
        min_phys = 90 if is_endgame else 50
        for mod in item.mods:
            if m := _RE_INC_PHYS.search(mod.text):
                if int(m.group(1)) >= min_phys:
                    reasons.append(f"{m.group(1)}% Phys")
            if m := _RE_FLAT_DMG.search(mod.text):
                if m.group(3).lower() in ("physical", "lightning"):
                    reasons.append(f"Flat {m.group(3)}")
            if m := _RE_MELEE_LVL.search(mod.text):
                reasons.append(f"+{m.group(1)} Melee Skills")
        if stats.attack_speed_pct >= (15 if is_endgame else 10):
            reasons.append(f"+{stats.attack_speed_pct}% Attack Speed")
    else:
        if target_slot == "Boots" and stats.movement_speed >= (25 if is_endgame else 15):
            reasons.append(f"+{stats.movement_speed}% MS")
        if stats.max_life >= (75 if is_endgame else 40):
            reasons.append(f"+{stats.max_life} Life")
        min_res = 25 if is_endgame else 15
        for elem, val in (
            ("fire", stats.fire_res),
            ("cold", stats.cold_res),
            ("lightning", stats.lightning_res),
            ("chaos", stats.chaos_res),
        ):
            if val >= min_res and profile.res_gaps.get(elem, 0) < 0:
                reasons.append(f"+{val}% {elem.capitalize()} Res (fills gap)")
        if stats.spirit >= 25:
            reasons.append(f"+{stats.spirit} Spirit")

    # Deduplicate reasons
    reasons = list(dict.fromkeys(reasons))
    if not reasons:
        return None

    # In endgame require at least 2 strong signals or a top tier + build match
    if is_endgame and len(reasons) < 2:
        return None

    exp_count = len(item.explicit_mods)
    if exp_count <= 1:
        step = "Use Orb of Augmentation, then Regal Orb if the 2nd mod hits."
    else:
        step = "Use a Regal Orb to upgrade this strong 2-mod Magic base to Rare."

    return LocalDecision(
        result=EvalResult(
            verdict=Verdict.CRAFT,
            comparison_badge=f"MAGIC CRAFT BASE ({target_slot})",
            summary=f"Promising Magic base ({', '.join(reasons[:3])}). {step}",
            source="local",
            tokens_used=0,
        ),
        needs_ai=False,
        target_slot=target_slot,
    )


@dataclass
class LocalDecision:
    result: EvalResult
    needs_ai: bool = False
    target_slot: Optional[str] = None
    trade_signals: list[str] = field(default_factory=list)


def detect_offmeta_trade_signals(item: ParsedItem) -> list[str]:
    """Detect high-value PoE 2 modifiers sought by meta builds on the trade market."""
    signals: list[str] = []
    if item.rarity == ItemRarity.UNIQUE:
        signals.append("Unique item")

    stats = extract_item_stats(item)
    cls_low = item.item_class.lower()
    # Every Sceptre has 100 base Spirit inherently — only flag high-roll Spirit (>= 165) on Sceptres!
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
            if lvl >= 2:
                signals.append(f"+{lvl} {tag} Skills")
        if m := _RE_RARITY_MOD.search(mod.text):
            if int(m.group(1)) >= 35:
                signals.append(f"{m.group(1)}% Item Rarity")

    return signals


def score_non_weapon_item(item: ParsedItem, profile: BuildProfile) -> float:
    """Compute a build-weighted score for armour and jewellery using BuildProfile weights & res gaps."""
    w = profile.stat_weights
    s = extract_item_stats(item)
    gaps = profile.res_gaps

    # Extra multiplier for resistances that actively fill a missing cap gap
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

    if item.defenses:
        score += item.defenses.evasion * 0.04 * w.get("evasion", 0.5)
        score += item.defenses.armour * 0.035 * w.get("armour", 0.4)
        score += item.defenses.energy_shield * 0.06 * w.get("energy_shield", 0.2)

    for mod in item.mods:
        if m := _RE_ELECTROCUTE.search(mod.text):
            score += int(m.group(1)) * 0.45 * w.get("electrocute_buildup", 0.5)
        if m := _RE_MELEE_LVL.search(mod.text):
            score += int(m.group(1)) * 18.0 * w.get("melee_skill_levels", 0.9)
        if m := _RE_FLAT_DMG.search(mod.text):
            avg_flat = (int(m.group(1)) + int(m.group(2))) / 2.0
            elem = m.group(3).lower()
            elem_w = (
                w.get("weapon_pdps", 1.0)
                if elem == "physical"
                else (w.get("weapon_lightning_dps", 0.85) if elem == "lightning" else 0.55)
            )
            score += avg_flat * 0.85 * elem_w
        if m := _RE_INC_ELE_DMG.search(mod.text):
            elem = m.group(2).lower()
            elem_w = w.get("weapon_lightning_dps", 0.8) if elem in ("lightning", "elemental") else 0.4
            score += int(m.group(1)) * 0.45 * elem_w
        if m := _RE_LEECH.search(mod.text):
            pct_leech = float(m.group(1))
            score += pct_leech * (3.5 if m.group(2).lower() == "life" else 1.8)
        if m := _RE_CRIT.search(mod.text):
            val = int(m.group(1) or m.group(3) or 0)
            score += val * 0.35
        if m := _RE_ACCURACY.search(mod.text):
            score += min(12.0, int(m.group(1)) * 0.04)

    # Normalized PoE 2 extra stats (1.0 good roll ~= 12 pts, weighted by build profile)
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
        "elem_damage": w.get("weapon_lightning_dps", 0.6) * 0.65,
        "crit_damage": 0.45,
        "es_pct": w.get("energy_shield", 0.2),
        "global_def_pct": max(w.get("armour", 0.4), w.get("evasion", 0.4), w.get("energy_shield", 0.2)),
    }
    for key, val in s.extra_stats.items():
        norm = STAT_NORMS.get(key)
        ew = extra_weight_map.get(key, 0.0)
        if norm and ew > 0:
            score += 12.0 * ew * (val / norm)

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
        # If one Ring is Unique and the other is non-Unique, compare against the non-Unique Ring first!
        r1_uniq = r1.item.rarity == ItemRarity.UNIQUE
        r2_uniq = r2.item.rarity == ItemRarity.UNIQUE
        if r1_uniq and not r2_uniq:
            return "Ring 2", r2
        if r2_uniq and not r1_uniq:
            return "Ring 1", r1
        return ("Ring 1", r1) if r1.slot_score <= r2.slot_score else ("Ring 2", r2)
    if mapped == "Charm 1":
        # Compare against all 3 charm slots: prefer empty slot, else weakest non-Unique (or weakest overall)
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
    weights = profile.stat_weights
    pdps_w = weights.get("weapon_pdps", 1.0)
    light_w = weights.get("weapon_lightning_dps", 0.85)
    other_ele = max(0.0, w.edps - w.lightning_dps)
    return round(
        w.pdps * pdps_w + w.lightning_dps * light_w + other_ele * 0.7 + w.chaos_dps * 0.65,
        1,
    )


def _find_matching_equipped_slot(
    item: ParsedItem,
    gear: EquippedGearState,
) -> Optional[tuple[str, EquippedSlotItem]]:
    """Return (slot, equipped_item) if the scanned item is already equipped on the character."""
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


def _build_stat_deltas(item: ParsedItem, equipped: EquippedSlotItem) -> list[str]:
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

    c = extract_item_stats(item)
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


def evaluate_locally(
    item: ParsedItem,
    profile: Optional[BuildProfile],
    gear: EquippedGearState,
) -> LocalDecision:
    """Tier 1 deterministic evaluation. Checks Currently Equipped first, then clear upgrades/downgrades."""
    # 0. FIRST CHECK: Is this item already equipped on the character?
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

    # 0. Normal (White) Orb of Chance chase bases (e.g. Heavy Belt -> Headhunter, Stellar Amulet -> Astramentis)
    # Checked before class filters & slot downgrades so valuable white bases are never vendored!
    chance_dec = check_normal_chance_base(item)
    if chance_dec is not None:
        return chance_dec

    trade_signals = detect_offmeta_trade_signals(item)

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

    # 1. Hard filter: incompatible weapon/offhand classes for this build
    _caster_weapons = {"wands", "sceptres", "staves"}
    rejected_lower = {c.lower() for c in profile.weapon_constraints.rejected_classes}
    allowed_lower = {c.lower() for c in profile.weapon_constraints.allowed_classes}
    cls_low = item.item_class.lower()

    # PoE 2 weapon-skill binding: martial weapons (Swords, Quarterstaves, Maces, Axes, Spears, etc.)
    # have exclusive skill gems. If Weapon 1 is a martial weapon, any different martial class is incompatible.
    w1_eq = gear.slots.get("Weapon 1")
    w1_cls = w1_eq.item.item_class.lower() if w1_eq else ""
    martial_mismatch = (
        bool(w1_cls)
        and is_weapon_class(cls_low)
        and is_weapon_class(w1_cls)
        and cls_low != w1_cls
        and not (cls_low in _caster_weapons and w1_cls in _caster_weapons)
    )

    # Off-hand (Tower Shields, Crest Shields, Targes, Bucklers, Foci, Quivers) cannot be worn
    # alongside a Two-Handed weapon (except Quivers with Bows).
    offhand_mismatch = (
        bool(w1_cls)
        and is_offhand_class(cls_low)
        and is_two_handed_weapon(w1_cls)
        and not (w1_cls in ("bows", "bow") and cls_low in ("quivers", "quiver"))
    )

    is_incompatible_weapon = (
        cls_low in rejected_lower
        or (bool(allowed_lower) and is_weapon_class(cls_low) and cls_low not in allowed_lower)
        or martial_mismatch
        or offhand_mismatch
    )
    if is_incompatible_weapon:
        if offhand_mismatch and w1_eq is not None:
            reason_prefix = (
                f"Off-hand ({item.item_class}) cannot be equipped with your {w1_eq.item.item_class}."
            )
        elif martial_mismatch and w1_eq is not None:
            reason_prefix = (
                f"Wrong weapon type ({item.item_class}) — your build uses {w1_eq.item.item_class}."
            )
        else:
            reason_prefix = f"Incompatible class ({item.item_class}) for your build."
        if trade_signals:
            return LocalDecision(
                result=EvalResult(
                    verdict=Verdict.TRADE,
                    summary=f"{reason_prefix} Has trade signals ({', '.join(trade_signals)}).",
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
                summary=f"{reason_prefix} {disp_reason}",
                source="local",
                tokens_used=0,
            ),
            needs_ai=False,
        )

    target_slot, equipped = _resolve_comparison_slot(item, gear)
    if target_slot is None:
        # Jewels, Flasks, Charms, Waystones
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

    # 2. Empty slot check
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

    # 3. Uniques always benefit from AI nuance (check trade value before disenchanting!)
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

    # 3b. Magic (Blue) items: check Augmentation / Regal Orb crafting potential before discarding!
    magic_craft = evaluate_magic_craft_potential(item, profile, target_slot, stage)

    # 4. Weapon DPS comparison (level-aware thresholds)
    wpn_up_ratio = 1.10 if stage == "early_campaign" else (1.12 if stage == "late_campaign" else 1.15)
    wpn_down_ratio = 0.80

    if target_slot == "Weapon 1" and item.weapon and item.weapon.total_dps > 0:
        cand_dps = _effective_weapon_dps(item, profile)
        eq_dps = _effective_weapon_dps(equipped.item, profile)

        if eq_dps <= 0:
            return LocalDecision(
                result=EvalResult(
                    verdict=Verdict.EQUIP,
                    summary=f"Strong weapon ({item.weapon.total_dps:.1f} DPS) — current Weapon 1 has no recorded DPS.",
                    source="local",
                    score=cand_dps,
                    tokens_used=0,
                ),
                needs_ai=False,
                target_slot=target_slot,
            )

        ratio = cand_dps / eq_dps
        pct = int(round((ratio - 1.0) * 100))
        deltas = _build_stat_deltas(item, equipped)
        attr_ok = (
            item.requirements.str_req <= profile.attr_totals.get("str", 999)
            and item.requirements.dex_req <= profile.attr_totals.get("dex", 999)
            and item.requirements.int_req <= profile.attr_totals.get("int", 999)
        )

        if ratio >= wpn_up_ratio and attr_ok:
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
                    target_slot=target_slot,
                    trade_signals=trade_signals,
                )
            return LocalDecision(
                result=EvalResult(
                    verdict=Verdict.EQUIP,
                    comparison_badge=f"UPGRADE ({pct:+d}% vs {equipped.item.name})",
                    stat_deltas=deltas,
                    summary=f"Clear weapon upgrade (+{pct}% effective DPS) and meets all attribute reqs.",
                    source="local",
                    score=cand_dps,
                    tokens_used=0,
                ),
                needs_ai=False,
                target_slot=target_slot,
            )

        if magic_craft is not None:
            magic_craft.result.stat_deltas = deltas
            return magic_craft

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
                target_slot=target_slot,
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
            target_slot=target_slot,
            trade_signals=trade_signals,
        )

    # 5. Dedicated 0-token deterministic Flask & Charm comparison (inspired by Exile Advisor)
    if target_slot in ("Life Flask", "Mana Flask", "Charm 1", "Charm 2", "Charm 3"):
        return _compare_flask_or_charm(
            item=item,
            gear=gear,
            target_slot=target_slot,
            equipped=equipped,
            stage=stage,
            trade_signals=trade_signals,
        )

    # 6. Armour & Jewellery weighted comparison + Equipped-Unique protection + Safe % math
    cand_score = score_non_weapon_item(item, profile)
    eq_score = score_non_weapon_item(equipped.item, profile)
    deltas = _build_stat_deltas(item, equipped)
    slot_tag = (
        f"{target_slot}: {equipped.item.name}"
        if target_slot in ("Ring 1", "Ring 2")
        else equipped.item.name
    )

    # 6a. CRITICAL: Never auto-replace an EQUIPPED UNIQUE with local numeric math!
    if equipped.item.rarity == ItemRarity.UNIQUE:
        min_vs_unique = (
            28.0 if stage == "early_campaign" else (42.0 if stage == "late_campaign" else 55.0)
        )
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

    cand_stats = extract_item_stats(item)
    eq_stats = equipped.stats

    breaks_attr = False
    for attr_key, cand_val, eq_val in (
        ("str", cand_stats.str_bonus, eq_stats.str_bonus),
        ("dex", cand_stats.dex_bonus, eq_stats.dex_bonus),
        ("int", cand_stats.int_bonus, eq_stats.int_bonus),
    ):
        projected_margin = profile.attr_margins.get(attr_key, 0) - eq_val + cand_val
        if projected_margin < 0:
            breaks_attr = True

    breaks_res = False
    for res_key, cand_val, eq_val in (
        ("fire", cand_stats.fire_res, eq_stats.fire_res),
        ("cold", cand_stats.cold_res, eq_stats.cold_res),
        ("lightning", cand_stats.lightning_res, eq_stats.lightning_res),
    ):
        cur_total = profile.res_totals.get(res_key, 0)
        cap = profile.res_caps.get(res_key, 75)
        if cur_total >= cap and (cur_total - eq_val + cand_val) < cap:
            breaks_res = True

    # Safe denominator floor prevents absurd +1540% explosions on low-score slots
    denom = max(15.0, eq_score)
    ratio = cand_score / denom
    pct = int(round((ratio - 1.0) * 100))

    armour_up_ratio = 1.15 if stage == "early_campaign" else (1.18 if stage == "late_campaign" else 1.22)
    min_abs_gain = 10.0 if stage == "early_campaign" else (12.0 if stage == "late_campaign" else 16.0)

    if (
        ratio >= armour_up_ratio
        and (cand_score - eq_score) >= min_abs_gain
        and not breaks_attr
        and not breaks_res
    ):
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.EQUIP,
                comparison_badge=f"UPGRADE ({pct:+d}% vs {slot_tag})",
                stat_deltas=deltas,
                summary=f"Safe mathematical upgrade over {slot_tag} ({pct:+d}% build score, preserves res caps & gem attributes).",
                source="local",
                score=cand_score,
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot=target_slot,
        )

    if magic_craft is not None:
        magic_craft.result.stat_deltas = deltas
        return magic_craft

    # 6b. Rune-socket potential projection (0 tokens): empty rune sockets can flip a near-upgrade!
    potential_note = _compute_rune_potential(item, cand_score, eq_score, profile)
    if potential_note is not None and not breaks_attr and not breaks_res:
        return LocalDecision(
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
        )

    if cand_score <= eq_score * 0.75 and not trade_signals:
        disp_verdict, disp_reason = pick_disposal_verdict(item, stage)
        return LocalDecision(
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
        )

    # Grey zone / attribute or res trade-off / off-meta trade potential -> Tier 2 AI
    label = "UPGRADE?" if pct >= 10 else ("DOWNGRADE?" if pct <= -10 else "SIDEGRADE")
    return LocalDecision(
        result=EvalResult(
            verdict=Verdict.SIDEGRADE,
            comparison_badge=f"{label} ({pct:+d}% vs {slot_tag})",
            stat_deltas=deltas,
            potential_note=potential_note,
            summary=f"Compared against {slot_tag} — escalating trade-off to AI.",
            trade_hint=", ".join(trade_signals) if trade_signals else None,
            source="local",
            score=cand_score,
            tokens_used=0,
        ),
        needs_ai=True,
        target_slot=target_slot,
        trade_signals=trade_signals,
    )


# ---------------- Deterministic Flask & Charm Comparator (0 tokens) ----------------

_RE_FC_RECOVER = re.compile(r"Recovers\s+(\d+)\s+(?:Life|Mana)\s+over\s+([\d.]+)\s+Seconds?", re.IGNORECASE)
_RE_FC_LASTS = re.compile(r"Lasts\s+([\d.]+)\s+Seconds?", re.IGNORECASE)
_RE_FC_CHARGES = re.compile(r"Consumes\s+(\d+)\s*(?:\([^)]*\))?\s+of\s+(\d+)\s*(?:\([^)]*\))?\s+Charges", re.IGNORECASE)
_RE_FC_GAIN = re.compile(r"(\d+)%\s+(increased|reduced)\s+Charges\s+gained", re.IGNORECASE)
_RE_FC_INSTANT = re.compile(r"(\d+)%\s+of\s+Recovery\s+applied\s+Instantly", re.IGNORECASE)

_CHARM_PROTECTIONS = {
    "ruby charm": "Fire damage / Ignite",
    "sapphire charm": "Cold damage / Freeze",
    "topaz charm": "Lightning damage / Shock",
    "amethyst charm": "Chaos damage",
    "stone charm": "Stun",
    "thawing charm": "Freeze",
    "dousing charm": "Ignite",
    "grounding charm": "Shock",
    "staunching charm": "Bleeding",
    "antidote charm": "Poison",
    "silver charm": "Slows / Onslaught",
    "golden charm": "Item Rarity",
}


def extract_flask_charm_metrics(item: ParsedItem) -> dict[str, float]:
    """Extract numeric utility metrics from PoE 2 Life/Mana Flask or Charm clipboard text."""
    text = item.raw_text or "\n".join(m.text for m in item.mods)
    metrics: dict[str, float] = {
        "recover": 0.0,
        "duration": 0.0,
        "speed": 0.0,
        "uses": 0.0,
        "charge_gain": 0.0,
        "instant": 0.0,
    }
    if m := _RE_FC_RECOVER.search(text):
        rec = float(m.group(1))
        dur = max(0.1, float(m.group(2)))
        metrics["recover"] = rec
        metrics["duration"] = dur
        metrics["speed"] = round(rec / dur, 1)
    elif m := _RE_FC_LASTS.search(text):
        metrics["duration"] = float(m.group(1))

    if m := _RE_FC_CHARGES.search(text):
        per_use = max(1, int(m.group(1)))
        max_ch = int(m.group(2))
        metrics["uses"] = float(max_ch // per_use)

    if m := _RE_FC_GAIN.search(text):
        val = float(m.group(1))
        metrics["charge_gain"] = val if m.group(2).lower() == "increased" else -val

    if m := _RE_FC_INSTANT.search(text):
        metrics["instant"] = float(m.group(1))

    return metrics


def _canonical_charm_base(name: str) -> str:
    """Extract canonical PoE 2 charm base (e.g. 'Ruby Charm of the Constant' -> 'ruby charm')."""
    low = (name or "").strip().lower()
    for base in _CHARM_PROTECTIONS:
        if base in low:
            return base
    return low


def _compare_flask_or_charm(
    item: ParsedItem,
    gear: EquippedGearState,
    target_slot: str,
    equipped: EquippedSlotItem,
    stage: str,
    trade_signals: list[str],
) -> LocalDecision:
    """Fast 0-token comparison for PoE 2 Life/Mana Flasks and Charms (Unique still escalates to AI)."""
    is_charm = target_slot.startswith("Charm")

    # For Charms, prefer comparing against an equipped Charm with the exact same canonical base!
    same_base_slot: Optional[str] = None
    same_base_eq: Optional[EquippedSlotItem] = None
    if is_charm:
        cand_base = _canonical_charm_base(item.base_type or item.name)
        for cs in ("Charm 1", "Charm 2", "Charm 3"):
            eq_c = gear.slots.get(cs)
            if eq_c and _canonical_charm_base(eq_c.item.base_type or eq_c.item.name) == cand_base:
                same_base_slot = cs
                same_base_eq = eq_c
                break

    comp_slot = same_base_slot or target_slot
    comp_eq = same_base_eq or equipped
    slot_tag = f"{comp_slot}: {comp_eq.item.name}"

    if comp_eq.item.rarity == ItemRarity.UNIQUE:
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.SIDEGRADE,
                comparison_badge=f"vs Unique {slot_tag}",
                summary=f"Your {comp_slot} is a Unique ({comp_eq.item.name}) — escalating to AI to weigh its unique effect.",
                source="local",
                tokens_used=0,
            ),
            needs_ai=True,
            target_slot=comp_slot,
            trade_signals=trade_signals,
        )

    # Charm with a different base than all 3 equipped charms -> situational utility choice (0 tokens!)
    if is_charm and same_base_eq is None:
        base_low = _canonical_charm_base(item.base_type or item.name)
        prot = _CHARM_PROTECTIONS.get(base_low, "situational utility")
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.SIDEGRADE,
                comparison_badge=f"SITUATIONAL CHARM (vs {comp_slot})",
                summary=f"{item.base_type} guards against {prot}. Keep in stash if you need that protection over {comp_eq.item.name}.",
                source="local",
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot=comp_slot,
        )

    cm = extract_flask_charm_metrics(item)
    em = extract_flask_charm_metrics(comp_eq.item)

    deltas: list[str] = []
    pts = 0
    if is_charm:
        comparisons = (
            ("uses", "Uses", 2),
            ("charge_gain", "Charge Gain %", 2),
            ("duration", "Duration", 1),
        )
    else:
        comparisons = (
            ("recover", "Recovery", 2),
            ("uses", "Uses", 2),
            ("speed", "Rec/s", 1),
            ("instant", "Instant %", 1),
            ("charge_gain", "Charge Gain %", 1),
        )

    for key, label, wt in comparisons:
        diff = cm[key] - em[key]
        if abs(diff) >= 0.15:
            pts += wt if diff > 0 else -wt
            if key in ("duration", "speed"):
                deltas.append(f"{label} {diff:+.1f}")
            else:
                deltas.append(f"{label} {int(round(diff)):+d}")

    # Fallback on item_level if raw metrics weren't present (e.g. minimal PoB flask text)
    if not deltas:
        ilvl_diff = item.item_level - comp_eq.item.item_level
        if ilvl_diff >= 6:
            pts = 2
            deltas.append(f"iLvl {ilvl_diff:+d}")
        elif ilvl_diff <= -6:
            pts = -2
            deltas.append(f"iLvl {ilvl_diff:+d}")

    if pts >= 2:
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.EQUIP,
                comparison_badge=f"UPGRADE vs {slot_tag}",
                stat_deltas=deltas,
                summary=f"Stronger {comp_slot} than {comp_eq.item.name} ({', '.join(deltas[:3])}).",
                source="local",
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot=comp_slot,
        )

    if pts <= -2 and not trade_signals:
        disp_verdict, disp_reason = pick_disposal_verdict(item, stage)
        return LocalDecision(
            result=EvalResult(
                verdict=disp_verdict,
                comparison_badge=f"DOWNGRADE vs {slot_tag}",
                stat_deltas=deltas,
                summary=f"Weaker than {comp_eq.item.name}. {disp_reason}",
                source="local",
                tokens_used=0,
            ),
            needs_ai=False,
            target_slot=comp_slot,
        )

    return LocalDecision(
        result=EvalResult(
            verdict=Verdict.SIDEGRADE,
            comparison_badge=f"SIDEGRADE vs {slot_tag}",
            stat_deltas=deltas,
            summary=f"Similar utility to {comp_eq.item.name} — pick whichever mod/recovery feel you prefer.",
            source="local",
            tokens_used=0,
        ),
        needs_ai=False,
        target_slot=comp_slot,
    )


def _compute_rune_potential(
    item: ParsedItem,
    cand_score: float,
    eq_score: float,
    profile: BuildProfile,
) -> Optional[str]:
    """Project whether filling empty Rune socket(s) turns a near-upgrade armour piece into an upgrade (0 tokens)."""
    empty_sockets = max(0, item.sockets - len(item.rune_mods))
    if empty_sockets <= 0 or item.corrupted:
        return None
    # Only project on gear that can take Armour/Shield Runes
    cls_low = item.item_class.lower()
    if not any(k in cls_low for k in ("body", "helmet", "glove", "boot", "shield", "targe", "buckler", "foci", "focus")):
        return None

    worst_res = min(("fire", "cold", "lightning"), key=lambda e: profile.res_gaps.get(e, 0))
    worst_gap = profile.res_gaps.get(worst_res, 0)
    if worst_gap < 0:
        rune_map = {
            "fire": "Desert Rune (+12% Fire Res)",
            "cold": "Glacial Rune (+12% Cold Res)",
            "lightning": "Storm Rune (+12% Lightning Res)",
        }
        rune_name = rune_map[worst_res]
        res_w = profile.stat_weights.get(f"{worst_res}_res", 0.7) * 1.55
        per_socket_gain = 12.0 * 0.75 * res_w
    else:
        rune_name = "Iron Rune (+20% Armour/Evasion)"
        per_socket_gain = 8.0

    projected_score = cand_score + per_socket_gain * empty_sockets
    if eq_score > 0 and cand_score < eq_score * 1.15 and projected_score >= eq_score * 1.05:
        proj_pct = int(round((projected_score / max(15.0, eq_score) - 1.0) * 100))
        return f"With {empty_sockets}x {rune_name}: becomes an UPGRADE ({proj_pct:+d}%)"
    return None
