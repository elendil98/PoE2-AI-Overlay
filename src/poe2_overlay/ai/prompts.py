"""Ultra-compact JSON payload serializer and English system prompt (~150-230 tokens)."""

from __future__ import annotations

import json
from typing import Optional

from poe2_overlay.core.local_rules import get_progression_stage
from poe2_overlay.core.models import (
    BuildBlueprint,
    BuildProfile,
    EquippedSlotItem,
    ParsedItem,
)

SYSTEM_PROMPT = (
    "You are an expert Path of Exile 2 item evaluator. "
    "Given minified JSON {b:build, eq:current_slot_item_or_null, it:candidate_item}, "
    "return ONLY valid JSON: "
    '{"v":"EQUIP"|"CRAFT"|"SIDEGRADE"|"TRADE"|"SELL","s":"1-2 short sentences in English explaining why based on progression stage (campaign vs endgame), '
    'build archetype, resistance gaps, and attribute margins","trade":"short meta build tag if valuable to sell, else null"}. '
    "Use EQUIP if it is an upgrade for this stage/build (warn if it breaks Str/Dex/Int margin or res cap). "
    "Use CRAFT if it is a Magic (Blue) item with strong mods worth upgrading with Augmentation/Regal Orbs. "
    "Use SIDEGRADE if close in power or swaps resistances/stats situationally. "
    "Use TRADE if weak for this build but valuable to sell to OTHER PLAYERS (meta builds or sought-after Uniques), and set 'trade' to the target build. "
    "Use SELL ONLY for vendor trash (worthless to other players) and set 'trade' to null."
)

CRAFT_SYSTEM_PROMPT = (
    "You are an expert Path of Exile 2 crafting advisor. "
    "Given minified JSON {b:build, it:equipped_item, craft:craft_state}, advise whether and how to craft THIS currently equipped item. "
    "PoE 2 rules: Augmentation Orb adds 2nd mod to Magic (0 risk); Regal Orb upgrades Magic->Rare +3rd mod (0 risk); "
    "Exalted Orb adds 1 mod to Rare with <6 mods (max 3 Prefixes + 3 Suffixes, 0 risk); "
    "Chaos Orb REMOVES 1 RANDOM mod and adds 1 new mod (RISKY — warn if it could brick Life, cap Res, or tight Str/Dex/Int margin!); "
    "Artificer's Orb adds Rune sockets; Whetstone/Scrap adds Quality up to 20%. "
    "Respect progression stage: in early/late campaign, advise DO NOT INVEST expensive Orbs (Exalted/Chaos) on low-iLvl gear that will be replaced soon, preferring cheap Quality/Rune/Augment. "
    "Return ONLY valid JSON: "
    '{"action":"SAFE CRAFT"|"SOCKET / RUNE"|"RISKY CHAOS"|"DO NOT INVEST",'
    '"s":"2 concise actionable sentences in English tailored to build, stage, open affixes, and res/attr gaps",'
    '"next_step":"short 3-7 word concrete action e.g. 1x Exalted Orb + Desert Rune, or Save currency for higher iLvl"}.'
)


def _compact_item(item: ParsedItem, max_mods: int = 8) -> dict[str, object]:
    data: dict[str, object] = {
        "cls": item.item_class,
        "rar": item.rarity.value,
        "ilvl": item.item_level,
    }
    if item.rarity.value == "Unique":
        data["name"] = item.name
    if item.weapon and item.weapon.total_dps > 0:
        w = item.weapon
        data["dps"] = {
            "tot": w.total_dps,
            "p": w.pdps,
            "e": w.edps,
            "aps": w.attacks_per_second,
        }
    if item.defenses:
        d = item.defenses
        defs = {
            k: v
            for k, v in (
                ("arm", d.armour),
                ("ev", d.evasion),
                ("es", d.energy_shield),
                ("sp", d.spirit),
            )
            if v
        }
        if defs:
            data["def"] = defs
    reqs = {
        k: v
        for k, v in (
            ("str", item.requirements.str_req),
            ("dex", item.requirements.dex_req),
            ("int", item.requirements.int_req),
        )
        if v
    }
    if reqs:
        data["req"] = reqs
    data["mods"] = [m.text for m in item.mods[:max_mods]]
    return data


def build_compact_eval_payload(
    item: ParsedItem,
    profile: BuildProfile,
    equipped_slot: Optional[EquippedSlotItem],
    blueprint: Optional[BuildBlueprint] = None,
    target_slot: Optional[str] = None,
) -> str:
    """Serialize minimal evaluation context to compact JSON without whitespace."""
    res_gap = {k: v for k, v in profile.res_gaps.items() if v < 0}
    build_ctx: dict[str, object] = {
        "arch": profile.character.archetype,
        "lvl": profile.character.level,
        "stg": get_progression_stage(profile.character.level),
        "skills": profile.character.skills[:5],
        "res_gap": res_gap,
        "attr_margin": profile.attr_margins,
    }
    if blueprint is not None:
        build_ctx["mode"] = blueprint.mode
        if target_slot:
            targets = blueprint.slot_targets.get(target_slot)
            if not targets and target_slot.startswith("Ring"):
                targets = (
                    blueprint.slot_targets.get("Ring")
                    or blueprint.slot_targets.get("Ring 1")
                    or blueprint.slot_targets.get("Rings")
                )
            if targets:
                build_ctx["slot_goal"] = targets[:3]

    payload = {
        "b": build_ctx,
        "eq": _compact_item(equipped_slot.item, max_mods=6) if equipped_slot else None,
        "it": _compact_item(item, max_mods=8),
    }
    return json.dumps(payload, separators=(",", ":"))


def build_compact_craft_payload(
    item: ParsedItem,
    profile: BuildProfile,
    craft_state: dict[str, object],
    blueprint: Optional[BuildBlueprint] = None,
    slot_name: Optional[str] = None,
) -> str:
    """Serialize minimal crafting context for an equipped item (~160-210 tokens)."""
    res_gap = {k: v for k, v in profile.res_gaps.items() if v < 0}
    build_ctx: dict[str, object] = {
        "arch": profile.character.archetype,
        "lvl": profile.character.level,
        "stg": get_progression_stage(profile.character.level),
        "skills": profile.character.skills[:4],
        "res_gap": res_gap,
        "attr_margin": profile.attr_margins,
    }
    if blueprint is not None and slot_name:
        targets = blueprint.slot_targets.get(slot_name)
        if not targets and slot_name.startswith("Ring"):
            targets = blueprint.slot_targets.get("Ring") or blueprint.slot_targets.get("Ring 1")
        if targets:
            build_ctx["slot_goal"] = targets[:4]

    it_data = _compact_item(item, max_mods=8)
    it_data["qual"] = item.quality
    it_data["sock"] = item.sockets
    # Include affix tiers when parsed from Alt-copy so Gemini knows which mod is weak/T8
    tiered_mods = []
    for m in item.mods[:8]:
        prefix = f"[{m.affix_kind or m.mod_type.value[:3].upper()} T{m.tier}] " if m.tier else ""
        tiered_mods.append(f"{prefix}{m.text}")
    it_data["mods"] = tiered_mods

    payload = {
        "b": build_ctx,
        "it": it_data,
        "craft": craft_state,
    }
    return json.dumps(payload, separators=(",", ":"))
