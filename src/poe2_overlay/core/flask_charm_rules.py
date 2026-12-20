"""Deterministic 0-token comparator for Path of Exile 2 Life/Mana Flasks and Charms."""

from __future__ import annotations

import re
from typing import Optional

from poe2_overlay.core.disposal_rules import LocalDecision, pick_disposal_verdict
from poe2_overlay.core.item_parser import sanitize_poe2_line
from poe2_overlay.core.models import (
    EquippedGearState,
    EquippedSlotItem,
    EvalResult,
    ItemRarity,
    ParsedItem,
    Verdict,
)

_RE_FC_RECOVER = re.compile(
    r"Recovers\s+(\d+)(?:\s*\([^)]*\))?\s+(?:Life|Mana)\s+over\s+([\d.,]+)(?:\s*\([^)]*\))?\s+Seconds?",
    re.IGNORECASE,
)
_RE_FC_LASTS = re.compile(
    r"Lasts\s+([\d.,]+)(?:\s*\([^)]*\))?\s+Seconds?",
    re.IGNORECASE,
)
_RE_FC_CHARGES = re.compile(
    r"Consumes\s+(\d+)\s*(?:\([^)]*\))?\s+of\s+(\d+)\s*(?:\([^)]*\))?\s+Charges",
    re.IGNORECASE,
)
_RE_FC_GAIN = re.compile(r"(\d+)%\s+(increased|reduced)\s+Charges\s+gained", re.IGNORECASE)
_RE_FC_INSTANT = re.compile(r"(\d+)%\s+of\s+Recovery\s+applied\s+Instantly", re.IGNORECASE)

CHARM_PROTECTIONS: dict[str, str] = {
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


def canonical_charm_base(name: str) -> str:
    """Extract canonical PoE 2 charm base (e.g. 'Ruby Charm of the Constant' -> 'ruby charm')."""
    low = (name or "").strip().lower()
    for base in CHARM_PROTECTIONS:
        if base in low:
            return base
    return low


def extract_flask_charm_metrics(item: ParsedItem) -> dict[str, float]:
    """Extract numeric utility metrics from sanitized PoE 2 Life/Mana Flask or Charm text."""
    raw_lines = (item.raw_text or "").splitlines() or [m.text for m in item.mods]
    text = "\n".join(sanitize_poe2_line(ln) for ln in raw_lines)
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
        dur = max(0.1, float(m.group(2).replace(",", ".")))
        metrics["recover"] = rec
        metrics["duration"] = dur
        metrics["speed"] = round(rec / dur, 1)
    elif m := _RE_FC_LASTS.search(text):
        metrics["duration"] = float(m.group(1).replace(",", "."))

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


def compare_flask_or_charm(
    item: ParsedItem,
    gear: EquippedGearState,
    target_slot: str,
    equipped: EquippedSlotItem,
    stage: str,
    trade_signals: list[str],
) -> LocalDecision:
    """Fast 0-token comparison for PoE 2 Life/Mana Flasks and Charms (Unique still escalates to AI)."""
    is_charm = target_slot.startswith("Charm")

    same_base_slot: Optional[str] = None
    same_base_eq: Optional[EquippedSlotItem] = None
    if is_charm:
        cand_base = canonical_charm_base(item.base_type or item.name)
        for cs in ("Charm 1", "Charm 2", "Charm 3"):
            eq_c = gear.slots.get(cs)
            if eq_c and canonical_charm_base(eq_c.item.base_type or eq_c.item.name) == cand_base:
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

    if is_charm and same_base_eq is None:
        base_low = canonical_charm_base(item.base_type or item.name)
        prot = CHARM_PROTECTIONS.get(base_low, "situational utility")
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

    # Fail-safe guardrail ("Never Silent Zero")
    if not is_charm and ((cm["recover"] == 0) != (em["recover"] == 0)):
        return LocalDecision(
            result=EvalResult(
                verdict=Verdict.SIDEGRADE,
                comparison_badge=f"COMPARE vs {slot_tag}",
                summary=f"Could not read recovery stats cleanly on one flask ({comp_eq.item.name}) — escalating to AI.",
                source="local",
                tokens_used=0,
            ),
            needs_ai=True,
            target_slot=comp_slot,
            trade_signals=trade_signals,
        )

    deltas: list[str] = []
    pts = 0
    if is_charm:
        comparisons: tuple[tuple[str, str, int], ...] = (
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
