"""Deterministic PoE 2 disposal, Orb of Chance white bases, and Magic (Blue) craft rules (0 tokens)."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

from poe2_overlay.config import BUNDLED_DATA_DIR, DATA_DIR
from poe2_overlay.core.models import (
    BuildProfile,
    EvalResult,
    ExtractedItemStats,
    ItemRarity,
    ParsedItem,
    Verdict,
)
from poe2_overlay.core.stat_extractor import extract_item_stats

logger = logging.getLogger("poe2_overlay.disposal")

_RE_MELEE_LVL = re.compile(r"\+(\d+)\s+to\s+Level\s+of\s+all\s+Melee\s+Skills", re.IGNORECASE)
_RE_INC_PHYS = re.compile(r"(\d+)%\s+increased\s+Physical\s+Damage", re.IGNORECASE)
_RE_FLAT_DMG = re.compile(
    r"Adds\s+(\d+)\s+to\s+(\d+)\s+(Physical|Lightning|Fire|Cold)\s+Damage", re.IGNORECASE
)


@dataclass
class LocalDecision:
    result: EvalResult
    needs_ai: bool = False
    target_slot: Optional[str] = None
    trade_signals: list[str] = field(default_factory=list)


@lru_cache(maxsize=1)
def load_chance_bases() -> dict[str, dict[str, str]]:
    """Load curated PoE 2 Normal (White) Orb of Chance chase bases from data/chance_bases.json."""
    path = DATA_DIR / "chance_bases.json"
    if not path.exists():
        path = BUNDLED_DATA_DIR / "chance_bases.json"
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {k.strip().lower(): v for k, v in raw.items() if isinstance(v, dict)}
    except Exception as exc:
        logger.warning("Failed to load chance_bases.json (%s): %s", path, exc)
    return {}


def check_normal_chance_base(item: ParsedItem) -> Optional[LocalDecision]:
    """Flag Normal (White) non-corrupted chase bases for Orb of Chance / bulk market sale (0 tokens)."""
    if item.rarity != ItemRarity.NORMAL or item.corrupted:
        return None
    base_key = (item.base_type or "").strip().lower()
    if not base_key:
        return None
    entry = load_chance_bases().get(base_key)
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


def _is_wrong_defense_base(item: ParsedItem, profile: BuildProfile) -> bool:
    """Return True if an armour base is purely a defense type the build does not scale (e.g. pure ES on Armour/Life)."""
    d = item.defenses
    if d is None:
        return False
    w = profile.stat_weights
    ar_w = w.get("armour", 0.4)
    ev_w = w.get("evasion", 0.4)
    es_w = w.get("energy_shield", 0.2)

    # Pure Energy Shield base on a non-ES build
    if d.energy_shield > 0 and d.armour == 0 and d.evasion == 0:
        if es_w <= 0.25 and max(ar_w, ev_w) >= 0.5:
            return True
    # Pure Armour base on a pure-ES build
    if d.armour > 0 and d.energy_shield == 0 and d.evasion == 0:
        if ar_w <= 0.25 and es_w >= 0.6:
            return True
    # Pure Evasion base on a pure-Armour/ES build
    if d.evasion > 0 and d.armour == 0 and d.energy_shield == 0:
        if ev_w <= 0.25 and max(ar_w, es_w) >= 0.6:
            return True
    return False


def evaluate_magic_craft_potential(
    item: ParsedItem,
    profile: BuildProfile,
    target_slot: str,
    stage: str,
    item_stats: Optional[ExtractedItemStats] = None,
) -> Optional[LocalDecision]:
    """Detect Magic (Blue) items worth upgrading with Augmentation / Regal Orbs (0 tokens)."""
    if item.rarity != ItemRarity.MAGIC or item.corrupted or item.unidentified:
        return None

    char_lvl = profile.character.level
    if item.item_level > 0 and char_lvl >= 15 and item.item_level < max(1, char_lvl - 14):
        return None

    # Skip armour bases whose defense type contradicts the build (e.g. pure ES on Armour/Life)
    if _is_wrong_defense_base(item, profile):
        return None

    stats = item_stats or extract_item_stats(item)
    w = profile.stat_weights
    reasons: list[str] = []
    is_endgame = stage == "endgame"
    is_late = stage == "late_campaign"

    if target_slot == "Weapon 1":
        min_phys = 90 if is_endgame else 55
        for mod in item.mods:
            if m := _RE_INC_PHYS.search(mod.text):
                if int(m.group(1)) >= min_phys:
                    reasons.append(f"{m.group(1)}% Phys")
            if m := _RE_FLAT_DMG.search(mod.text):
                if m.group(3).lower() in ("physical", "lightning", "fire", "cold"):
                    reasons.append(f"Flat {m.group(3)}")
            if m := _RE_MELEE_LVL.search(mod.text):
                if w.get("melee_skill_levels", 0.5) >= 0.4:
                    reasons.append(f"+{m.group(1)} Melee Skills")
        if stats.attack_speed_pct >= (15 if is_endgame else 12):
            reasons.append(f"+{stats.attack_speed_pct}% Attack Speed")
        if stats.extra_stats.get("spell_damage", 0.0) >= 50 and w.get("spell_damage", 0.0) >= 0.5:
            reasons.append("High Spell Damage")
        if stats.extra_stats.get("cast_speed", 0.0) >= 15 and w.get("cast_speed", 0.0) >= 0.5:
            reasons.append("High Cast Speed")
    else:
        # Boots MUST have strong Movement Speed to ever be worth crafting in PoE 2
        if target_slot == "Boots":
            min_ms = 25 if is_endgame else 20
            if stats.movement_speed < min_ms:
                return None
            reasons.append(f"+{stats.movement_speed}% MS")

        min_life = 75 if is_endgame else (55 if is_late else 40)
        if stats.max_life >= min_life and w.get("max_life", 0.8) >= 0.5:
            reasons.append(f"+{stats.max_life} Life")

        if (
            stats.extra_stats.get("es_pct", 0.0) >= (60 if is_endgame else 40)
            and w.get("energy_shield", 0.0) >= 0.5
        ):
            reasons.append("High ES%")

        min_res = 26 if is_endgame else (20 if is_late else 15)
        for elem, val in (
            ("fire", stats.fire_res),
            ("cold", stats.cold_res),
            ("lightning", stats.lightning_res),
            ("chaos", stats.chaos_res),
        ):
            if val >= min_res and profile.res_gaps.get(elem, 0) < 0:
                reasons.append(f"+{val}% {elem.capitalize()} Res (fills gap)")

        # Spirit only counts if the build scales Spirit/Minions/Spells or on Amulet with Life/ES
        wants_spirit = w.get("spirit", 0.0) >= 0.5 or w.get("minion_damage", 0.0) >= 0.5
        if stats.spirit >= 35 and (wants_spirit or (target_slot == "Amulet" and stats.max_life >= 45)):
            reasons.append(f"+{stats.spirit} Spirit")

    reasons = list(dict.fromkeys(reasons))
    if not reasons:
        return None

    exp_count = len(item.explicit_mods)
    # In endgame, or on a 2-mod Magic item in late campaign (ready for Regal), require 2 useful signals
    if is_endgame and len(reasons) < 2:
        return None
    if is_late and exp_count >= 2 and len(reasons) < 2:
        return None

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
