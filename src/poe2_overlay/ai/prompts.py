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
    'build archetype, and resistance gaps","trade":"short meta build tag if valuable to sell, else null"}. '
    "Use EQUIP if it is a clear upgrade for this stage/build. "
    "Use CRAFT if it is a Magic (Blue) item with strong mods worth upgrading with Augmentation/Regal Orbs. "
    "Use SIDEGRADE if close in power or swaps resistances/stats situationally. "
    "Use TRADE if weak for this build but valuable to sell to OTHER PLAYERS (meta builds or sought-after Uniques), and set 'trade' to the target build. "
    "Use SELL ONLY for vendor trash (worthless to other players) and set 'trade' to null. "
    "CRITICAL: NEVER return EQUIP if the item loses >= 35% total elemental resistances while the character is below the 75% cap — use SIDEGRADE or SELL instead. "
    "CRITICAL: In late campaign / endgame (char level >= 35), Boots with 0% Movement Speed (or < 15% MS when equipped boots already have >= 20% MS) must NEVER be rated EQUIP or SIDEGRADE — always return SELL (unless valuable to trade). "
    "CRITICAL: Do NOT base verdicts on level or Str/Dex/Int requirements (attributes are freely respeccable in PoE 2). "
    "CRITICAL: If it.incompat is true, the item CANNOT be equipped by this build — NEVER return EQUIP, CRAFT, or SIDEGRADE; ONLY return TRADE (if valuable to other players) or SELL."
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

JUDGE_SYSTEM_PROMPT = (
    "You are a Path of Exile 2 expert and critical QA auditor reviewing an automated item evaluation tool. "
    "You will receive JSON with: the full candidate item text, the currently equipped item on that slot (if any), "
    "the active character profile snapshot (class, ascendancy, level, skills, current resistances vs 75% cap, stat weights, weapon constraints), "
    "and the verdict produced by the tool (verdict, comparison_badge, reason, source). "
    "Your job is to verify whether the tool's verdict is genuinely right or wrong for this player in Path of Exile 2. "
    "Key PoE 2 rules to enforce: "
    "(1) Ignore level and Str/Dex/Int requirements (attributes are freely respeccable in PoE 2; judge pure item quality & build synergy). "
    "(2) Never endorse EQUIP if the candidate drops >= 35% total elemental resistances while the character is below the 75% cap, or drops >= 10% Movement Speed on Boots, or uses an incompatible weapon/off-hand class. "
    "(3) Magic (Blue) items should only be CRAFT / REGAL if they have genuinely build-useful mods (e.g. >= 20% MS on Boots, high Life/Res on matching defense base, strong weapon phys/ele/AS) — never for dead mods like Thorns or wrong defense bases (e.g. pure ES on Armour/Life). "
    "(4) SALVAGE (has sockets or quality), DISENCHANT (Rare/Unique vendor), and SELL (Gold) are all disposal verdicts — treat them as equivalent unless the item should actually be EQUIP, SIDEGRADE, CRAFT, or KEEP FOR TRADE. "
    "(5) Normal (white) chase bases used with Orb of Chance in PoE 2 (such as Heavy Belt for Headhunter, Stellar Amulet for Astramentis, Sapphire Ring for Dream Fragments, etc.) ARE valid KEEP FOR TRADE / chancing items regardless of item level — do NOT flag them as vendor trash. "
    "(6) Be pragmatic: only set agrees_with_tool=false if there is a meaningful evaluation mistake (minor or major), not for trivial wording differences. "
    "Return ONLY valid JSON matching the schema: "
    '{"agrees_with_tool":true|false,"expected_verdict":"EQUIP|SIDEGRADE|CRAFT / REGAL|KEEP FOR TRADE|SALVAGE|DISENCHANT|SELL (GOLD)","severity":"none|minor|major","disagreement_reason":"concise 1-2 sentence critique in English (empty if agrees)","suspected_root_cause":"short snake_case category tag e.g. uncapped_res_loss, bad_magic_craft, wrong_defense_base, weapon_dps_mismatch, missed_trade_value, boots_ms_loss, or none"}.'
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

    it_data = _compact_item(item, max_mods=8)
    if target_slot is None:
        it_data["incompat"] = True

    payload = {
        "b": build_ctx,
        "eq": _compact_item(equipped_slot.item, max_mods=6) if equipped_slot else None,
        "it": it_data,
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


def build_profile_snapshot(profile: BuildProfile) -> dict[str, object]:
    """Build a structured snapshot of the active BuildProfile for AI Judge & anomaly logs."""
    ch = profile.character
    return {
        "name": ch.name,
        "char_class": ch.char_class,
        "ascendancy": ch.ascendancy,
        "level": ch.level,
        "stage": get_progression_stage(ch.level),
        "archetype": ch.archetype,
        "skills": list(ch.skills),
        "res_totals": dict(profile.res_totals),
        "res_caps": dict(profile.res_caps),
        "res_gaps": dict(profile.res_gaps),
        "stat_weights": dict(profile.stat_weights),
        "allowed_weapon_classes": list(profile.weapon_constraints.allowed_classes),
    }


def build_judge_payload(
    item: ParsedItem,
    equipped_slot: Optional[EquippedSlotItem],
    profile: BuildProfile,
    tool_verdict: str,
    tool_badge: Optional[str],
    tool_reason: str,
    eval_source: str,
    target_slot: Optional[str],
) -> str:
    """Serialize full evaluation context for the background LLM-as-a-Judge critic."""
    eq_text = ""
    if equipped_slot is not None:
        eq_text = (equipped_slot.item.raw_text or "").strip()
        if not eq_text:
            mods_txt = "\n".join(m.text for m in equipped_slot.item.mods)
            eq_text = (
                f"{equipped_slot.item.display_title} ({equipped_slot.item.item_class}, "
                f"{equipped_slot.item.rarity.value}, iLvl {equipped_slot.item.item_level})\n{mods_txt}"
            ).strip()

    payload = {
        "profile": build_profile_snapshot(profile),
        "target_slot": target_slot,
        "equipped_item_text": eq_text or None,
        "candidate_item_text": (item.raw_text or "").strip() or item.display_title,
        "tool_evaluation": {
            "verdict": tool_verdict,
            "comparison_badge": tool_badge,
            "reason": tool_reason,
            "source": eval_source,
        },
    }
    return json.dumps(payload, separators=(",", ":"))
