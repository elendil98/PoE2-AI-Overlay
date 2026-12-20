"""Ultra-compact JSON payload serializer and English system prompt (~150-230 tokens)."""

from __future__ import annotations

import json
from typing import Optional

from poe2_overlay.core.local_rules import get_progression_stage
from poe2_overlay.core.models import (
    BuildBlueprint,
    BuildProfile,
    EquippedGearState,
    EquippedSlotItem,
    ParsedItem,
)
from poe2_overlay.quest_rewards import (
    compute_quest_reward_totals,
    format_quest_totals_summary,
)
from poe2_overlay.tree_diff import PassiveTreeDiff, diff_to_compact_dict

SYSTEM_PROMPT = (
    "You are an expert Path of Exile 2 item evaluator. "
    "Given minified JSON {b:build, eq:current_slot_item_or_null, it:candidate_item}, "
    "return ONLY valid JSON: "
    '{"v":"EQUIP"|"CRAFT"|"SIDEGRADE"|"TRADE"|"SELL","s":"1 concise sentence in English that clearly separates: (1) market value if any, (2) immediate impact vs equipped item, and (3) fit with the Target Build (archetype, keystones, resistance gaps, slot goals)","trade":"short meta build tag if valuable to sell, else null"}. '
    "Use EQUIP if it is a clear upgrade for this stage/build. "
    "Use CRAFT if it is a Magic (Blue) item with strong mods worth upgrading with Augmentation/Regal Orbs. "
    "Use SIDEGRADE if close in power or swaps resistances/stats situationally. "
    "Use TRADE if weak for this build but valuable to sell to OTHER PLAYERS (meta builds or sought-after Uniques), and set 'trade' to the target build. "
    "Use SELL ONLY for vendor trash (worthless to other players) and set 'trade' to null. "
    "CRITICAL: NEVER return EQUIP if the item loses >= 35% total elemental resistances while the character is below the 75% cap — use SIDEGRADE or SELL instead. "
    "CRITICAL: In late campaign / endgame (char level >= 35), Boots with 0% Movement Speed (or < 15% MS when equipped boots already have >= 20% MS) must NEVER be rated EQUIP or SIDEGRADE — always return SELL (unless valuable to trade). "
    "CRITICAL: Do NOT base verdicts on level or Str/Dex/Int requirements (attributes are freely respeccable in PoE 2). "
    "CRITICAL: Items with the Bejewelled property (it.bejewelled=true) CANNOT have Rune sockets added with an Artificer's Orb and cannot socket Runes — NEVER recommend Artificer's Orb, adding sockets, or socketing Runes on a Bejewelled item. "
    "CRITICAL: Always respect b.keystones (e.g., if Iron Reflexes is active, all Evasion Rating converts 1:1 into Armour — treat Evasion and Hybrid Armour/Evasion gear as equally valuable to pure Armour; if Chaos Inoculation is active, Life and Chaos Res are worthless and Energy Shield is primary). "
    "CRITICAL: If it.incompat is true, the item CANNOT be equipped by this build — NEVER return EQUIP, CRAFT, or SIDEGRADE; ONLY return TRADE (if valuable to other players) or SELL."
)

CRAFT_SYSTEM_PROMPT = (
    "You are an expert Path of Exile 2 crafting advisor. "
    "Given minified JSON {b:build, it:equipped_item, craft:craft_state}, advise whether and how to craft THIS currently equipped item. "
    "PoE 2 rules: Augmentation Orb adds 2nd mod to Magic (0 risk); Regal Orb upgrades Magic->Rare +3rd mod (0 risk); "
    "Exalted Orb adds 1 mod to Rare with <6 mods (max 3 Prefixes + 3 Suffixes, 0 risk); "
    "Chaos Orb REMOVES 1 RANDOM mod and adds 1 new mod (RISKY — warn if it could brick Life, cap Res, or tight Str/Dex/Int margin!); "
    "Artificer's Orb adds Rune sockets; Whetstone/Scrap adds Quality up to 20%. "
    "CRITICAL: Items with the Bejewelled property (it.bejewelled=true or craft.bejewelled=true) CANNOT have Rune sockets added with an Artificer's Orb and cannot socket Runes — NEVER return SOCKET / RUNE or recommend Artificer's Orb / Runes on a Bejewelled item! "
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
    "(6) Items with the Bejewelled property CANNOT have Rune sockets added with an Artificer's Orb and cannot socket Runes — flag it as an error if the tool recommends Artificer's Orb or socketing Runes on a Bejewelled item. "
    "(7) Respect profile.active_keystones (e.g., with Iron Reflexes active, Evasion Rating converts 1:1 into Armour, so Evasion and Hybrid Armour/Evasion bases are equivalent to pure Armour — never penalize Evasion as a wrong defense base when Iron Reflexes is active). "
    "(8) Be pragmatic: only set agrees_with_tool=false if there is a meaningful evaluation mistake (minor or major), not for trivial wording differences. "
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
    if item.is_bejewelled:
        data["bejewelled"] = True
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
    if profile.active_keystones:
        build_ctx["keystones"] = profile.active_keystones
    if profile.effective_defenses:
        build_ctx["eff_defs"] = profile.effective_defenses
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
    snap: dict[str, object] = {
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
        "active_keystones": list(profile.active_keystones),
        "effective_defenses": dict(profile.effective_defenses),
    }
    if profile.quest_rewards_set and profile.quest_rewards:
        snap["quest_rewards_summary"] = format_quest_totals_summary(
            compute_quest_reward_totals(profile.quest_rewards)
        )
    return snap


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


PROGRESSION_ROADMAP_SYSTEM_PROMPT = (
    "You are an expert Path of Exile 2 Build Progression Advisor. "
    "You receive JSON containing the player's REAL character state "
    "(current_level, char_class, ascendancy, archetype, core_skills, allowed_weapon_classes, "
    "stat_gaps, active_keystones, equipped_summary) and a passive_tree_diff "
    "(resolved node NAMES, effects, and regions — never invent node names outside the diff!). "
    "Return ONLY valid JSON with 3 structured sections:\n"
    '{"summary":"1 concise sentence describing the player\'s overall tree alignment",'
    '"to_add":[{"node":"Exact node name from passive_tree_diff.to_add","priority":"high|medium|low","reason":"Short reason tied to stat_gaps, Life/DPS, or Keystone unlock"}],'
    '"to_remove":[{"node":"Exact node name from passive_tree_diff.to_remove","reason":"Short reason why it is truly redundant or off-synergy with core_skills/weapon"}],'
    '"optional":[{"node":"Exact node name from passive_tree_diff.to_remove or to_add","reason":"Short reason to keep temporarily OR treat as long-term / amulet anoint candidate"}]}. '
    "CRITICAL RULES:\n"
    "1. TO ADD (Pathing & Distance): Do NOT give HIGH or MEDIUM priority to nodes in a distant region far from the character's class/starting area/current clusters. "
    "Move distant high-travel-cost nodes into `optional` (LONG-TERM) and note they may be expensive to path to or better obtained via an amulet anoint.\n"
    "2. TO REMOVE vs OPTIONAL / TRANSITIONAL: Any allocated node that provides useful attributes (Strength/Dexterity/Intelligence), "
    "crit defense / armour / defensive mitigation (e.g. Blade Catcher), or direct synergy with `core_skills` / `allowed_weapon_classes` "
    "(e.g. Lightning/Shock/Two-Handed nodes on a Lightning/2H build like Coursing Energy) MUST be placed in `optional` with a short note explaining why it is useful today — NOT in `to_remove`.\n"
    "3. Reserve `to_remove` STRICTLY for nodes that are genuinely redundant or clearly off-synergy with the player's active skills and weapon class.\n"
    "4. Hybrid multi-stat nodes (e.g. 1H/2H nodes like Armed to the Teeth): evaluate ALL stat lines of the node together. "
    "Do NOT put a hybrid node in `to_remove` if at least part of its stats synergize with `core_skills` or `allowed_weapon_classes` — "
    "instead classify it as `optional` (TRANSITIONAL) and explain which stat lines apply to the build.\n"
    "5. Order `to_add` strictly by priority (highest first), and never recommend respeccing a Keystone or node that patches an active resistance gap or tight attribute margin.\n"
    "6. List/Reason Consistency: Every item placed in `to_remove` MUST be genuinely recommended for respec. "
    "NEVER write 'should not be removed', 'keep', 'do not remove', or 'do not respec' inside a `to_remove` reason — "
    "if a node should be kept for defense, attributes, or synergy (like Iron Reflexes), place it in `optional` instead."
)


def build_progression_roadmap_payload(
    profile: BuildProfile,
    gear: EquippedGearState,
    tree_diff: PassiveTreeDiff,
) -> str:
    """Serialize real character state + name-resolved PassiveTreeDiff for the AI Roadmap generator."""
    equipped_summary: dict[str, str] = {}
    for slot, eq in gear.slots.items():
        if slot in ("Life Flask", "Mana Flask", "Charm 1", "Charm 2", "Charm 3"):
            continue
        item = eq.item
        label = f"{item.display_title} ({item.rarity.value}, iLvl {item.item_level})"
        if item.weapon and item.weapon.total_dps > 0:
            label += f" [{item.weapon.total_dps:.0f} DPS]"
        equipped_summary[slot] = label

    cls_name = profile.character.char_class
    if cls_name:
        tree_diff = tree_diff.model_copy(
            update={
                "to_add": tree_diff.to_add.model_copy(
                    update={
                        "keystones": [n.for_class(cls_name) for n in tree_diff.to_add.keystones],
                        "notables": [n.for_class(cls_name) for n in tree_diff.to_add.notables],
                    }
                ),
                "to_remove": tree_diff.to_remove.model_copy(
                    update={
                        "extra_keystones": [n.for_class(cls_name) for n in tree_diff.to_remove.extra_keystones],
                        "extra_notables": [n.for_class(cls_name) for n in tree_diff.to_remove.extra_notables],
                    }
                ),
            }
        )

    payload = {
        "current_level": profile.character.level,
        "char_class": profile.character.char_class,
        "ascendancy": profile.character.ascendancy,
        "archetype": profile.character.archetype,
        "core_skills": list(profile.character.skills[:10]),
        "allowed_weapon_classes": list(profile.weapon_constraints.allowed_classes),
        "stat_gaps": {
            "res_gaps": {k: v for k, v in profile.res_gaps.items() if v < 0},
            "attr_margins": dict(profile.attr_margins),
        },
        "active_keystones": list(profile.active_keystones),
        "equipped_summary": equipped_summary,
        "passive_tree_diff": diff_to_compact_dict(tree_diff),
    }
    return json.dumps(payload, separators=(",", ":"))
