"""Pure Stat Aggregator & What-If Evaluator with PoE 2 Keystone conversions (Iron Reflexes, CI, EB, RT)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Optional, Union

from pydantic import BaseModel, Field

from poe2_overlay.core.models import EquippedSlotItem, ParsedItem
from poe2_overlay.core.stat_extractor import extract_item_stats
from poe2_overlay.passive_resolver import PassiveBonuses

ItemInput = Union[EquippedSlotItem, ParsedItem]


class EffectiveCharacterStats(BaseModel):
    max_life: int = 0
    armour: int = 0
    evasion: int = 0
    energy_shield: int = 0
    raw_armour: int = 0
    raw_evasion: int = 0
    raw_energy_shield: int = 0
    res_totals: dict[str, int] = Field(
        default_factory=lambda: {"fire": 0, "cold": 0, "lightning": 0, "chaos": 0}
    )
    res_caps: dict[str, int] = Field(
        default_factory=lambda: {"fire": 75, "cold": 75, "lightning": 75, "chaos": 75}
    )
    res_gaps: dict[str, int] = Field(
        default_factory=lambda: {"fire": -75, "cold": -75, "lightning": -75, "chaos": -75}
    )
    attr_totals: dict[str, int] = Field(
        default_factory=lambda: {"str": 0, "dex": 0, "int": 0}
    )
    active_keystones: list[str] = Field(default_factory=list)
    effective_stat_weights: dict[str, float] = Field(default_factory=dict)


def has_keystone(active_keystones: Sequence[str], name: str) -> bool:
    target = name.strip().lower()
    return any(k.strip().lower() == target for k in active_keystones)


def apply_keystone_weight_adjustments(
    stat_weights: Mapping[str, float],
    active_keystones: Sequence[str],
) -> dict[str, float]:
    """Return a copy of stat_weights adjusted for active PoE 2 Keystones (e.g. Iron Reflexes)."""
    adjusted = dict(stat_weights)
    if not active_keystones:
        return adjusted

    if has_keystone(active_keystones, "Iron Reflexes"):
        ar_w = adjusted.get("armour", 0.7)
        ev_w = adjusted.get("evasion", 0.2)
        unified = max(ar_w, ev_w, 0.7)
        adjusted["armour"] = unified
        adjusted["evasion"] = unified

    if has_keystone(active_keystones, "Chaos Inoculation"):
        adjusted["max_life"] = 0.0
        adjusted["chaos_res"] = 0.0
        adjusted["energy_shield"] = max(adjusted.get("energy_shield", 0.8), 1.0)

    if has_keystone(active_keystones, "Eldritch Battery"):
        adjusted["energy_shield"] = max(adjusted.get("energy_shield", 0.4), 0.6)

    if has_keystone(active_keystones, "Resolute Technique"):
        adjusted["crit_chance"] = 0.0
        adjusted["crit_damage"] = 0.0

    return adjusted


def compute_effective_stats(
    equipped_items: Union[Mapping[str, ItemInput], Sequence[ItemInput]],
    passive_bonuses: Optional[PassiveBonuses] = None,
    active_keystones: Optional[Sequence[str]] = None,
    quest_rewards: Optional[Mapping[str, int]] = None,
    act_penalty: Optional[Mapping[str, int]] = None,
    *,
    base_stat_weights: Optional[Mapping[str, float]] = None,
    res_caps: Optional[Mapping[str, int]] = None,
) -> EffectiveCharacterStats:
    """Pure function computing real character totals after passive bonuses, quest/act offsets, and Keystones."""
    pb = passive_bonuses or PassiveBonuses()
    keystones = list(active_keystones or [])
    q_rew = dict(quest_rewards or {})
    a_pen = dict(act_penalty or {})
    caps = dict(res_caps or {"fire": 75, "cold": 75, "lightning": 75, "chaos": 75})

    items_iter: list[ItemInput] = (
        list(equipped_items.values())
        if isinstance(equipped_items, Mapping)
        else list(equipped_items)
    )

    flat_life = pb.max_life + q_rew.get("max_life", 0)
    life_pct = pb.life_pct
    raw_ar = 0
    raw_ev = 0
    raw_es = 0
    ar_pct = pb.armour_pct
    ev_pct = pb.evasion_pct
    es_pct = pb.energy_shield_pct

    res = {
        "fire": pb.fire_res + q_rew.get("fire", 0) + a_pen.get("fire", 0),
        "cold": pb.cold_res + q_rew.get("cold", 0) + a_pen.get("cold", 0),
        "lightning": pb.lightning_res + q_rew.get("lightning", 0) + a_pen.get("lightning", 0),
        "chaos": pb.chaos_res + q_rew.get("chaos", 0) + a_pen.get("chaos", 0),
    }
    attrs = {
        "str": pb.str_bonus + q_rew.get("str", 0),
        "dex": pb.dex_bonus + q_rew.get("dex", 0),
        "int": pb.int_bonus + q_rew.get("int", 0),
    }

    for entry in items_iter:
        if isinstance(entry, EquippedSlotItem):
            item = entry.item
            st = entry.stats
        else:
            item = entry
            st = extract_item_stats(item)

        flat_life += st.max_life
        life_pct += st.extra_stats.get("life_pct", 0.0)
        res["fire"] += st.fire_res
        res["cold"] += st.cold_res
        res["lightning"] += st.lightning_res
        res["chaos"] += st.chaos_res
        attrs["str"] += st.str_bonus
        attrs["dex"] += st.dex_bonus
        attrs["int"] += st.int_bonus

        if item.defenses is not None:
            raw_ar += item.defenses.armour
            raw_ev += item.defenses.evasion
            raw_es += item.defenses.energy_shield

        global_def = st.extra_stats.get("global_def_pct", 0.0)
        ar_pct += global_def
        ev_pct += global_def
        es_pct += global_def + st.extra_stats.get("es_pct", 0.0)

    # Strength grants +2 flat Life per point in PoE 2
    flat_life += attrs["str"] * 2
    eff_life = int(round(flat_life * (1.0 + life_pct / 100.0)))

    # Apply Keystone conversions
    if has_keystone(keystones, "Iron Reflexes"):
        # In PoE 2 Iron Reflexes converts all Evasion Rating to Armour (scaled by Armour %)
        eff_ar = int(round((raw_ar + raw_ev) * (1.0 + ar_pct / 100.0)))
        eff_ev = 0
    else:
        eff_ar = int(round(raw_ar * (1.0 + ar_pct / 100.0)))
        eff_ev = int(round(raw_ev * (1.0 + ev_pct / 100.0)))

    if has_keystone(keystones, "Eldritch Battery"):
        eff_es = 0
    else:
        eff_es = int(round(raw_es * (1.0 + es_pct / 100.0)))

    if has_keystone(keystones, "Chaos Inoculation"):
        eff_life = 1
        res["chaos"] = 100

    res_gaps = {k: min(0, res[k] - caps.get(k, 75)) for k in ("fire", "cold", "lightning", "chaos")}
    eff_weights = apply_keystone_weight_adjustments(base_stat_weights or {}, keystones)

    return EffectiveCharacterStats(
        max_life=eff_life,
        armour=eff_ar,
        evasion=eff_ev,
        energy_shield=eff_es,
        raw_armour=raw_ar,
        raw_evasion=raw_ev,
        raw_energy_shield=raw_es,
        res_totals=res,
        res_caps=caps,
        res_gaps=res_gaps,
        attr_totals=attrs,
        active_keystones=keystones,
        effective_stat_weights=eff_weights,
    )


def evaluate_what_if_swap(
    equipped_items: Mapping[str, ItemInput],
    slot: str,
    candidate_item: ParsedItem,
    passive_bonuses: Optional[PassiveBonuses] = None,
    active_keystones: Optional[Sequence[str]] = None,
    quest_rewards: Optional[Mapping[str, int]] = None,
    act_penalty: Optional[Mapping[str, int]] = None,
    *,
    base_stat_weights: Optional[Mapping[str, float]] = None,
) -> tuple[EffectiveCharacterStats, EffectiveCharacterStats]:
    """Return (before_stats, after_stats) for a hypothetical item swap in `slot`."""
    before = compute_effective_stats(
        equipped_items,
        passive_bonuses=passive_bonuses,
        active_keystones=active_keystones,
        quest_rewards=quest_rewards,
        act_penalty=act_penalty,
        base_stat_weights=base_stat_weights,
    )
    swapped: dict[str, ItemInput] = dict(equipped_items)
    swapped[slot] = candidate_item
    after = compute_effective_stats(
        swapped,
        passive_bonuses=passive_bonuses,
        active_keystones=active_keystones,
        quest_rewards=quest_rewards,
        act_penalty=act_penalty,
        base_stat_weights=base_stat_weights,
    )
    return before, after
