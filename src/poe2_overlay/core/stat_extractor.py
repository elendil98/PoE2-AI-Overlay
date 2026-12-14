"""Fast deterministic stat extraction and canonical slot mapping for PoE 2 items."""

from __future__ import annotations

import re
from typing import Optional

from poe2_overlay.core.models import ExtractedItemStats, ParsedItem

_RE_LIFE = re.compile(r"\+(\d+)\s+to\s+maximum\s+Life", re.IGNORECASE)
_RE_FIRE_RES = re.compile(r"([+\-]?\d+)%\s+to\s+Fire\s+Resistance", re.IGNORECASE)
_RE_COLD_RES = re.compile(r"([+\-]?\d+)%\s+to\s+Cold\s+Resistance", re.IGNORECASE)
_RE_LIGHT_RES = re.compile(r"([+\-]?\d+)%\s+to\s+Lightning\s+Resistance", re.IGNORECASE)
_RE_CHAOS_RES = re.compile(r"([+\-]?\d+)%\s+to\s+Chaos\s+Resistance", re.IGNORECASE)
_RE_ALL_ELE_RES = re.compile(
    r"([+\-]?\d+)%\s+to\s+all\s+Elemental\s+Resistances", re.IGNORECASE
)
_RE_DUAL_RES = re.compile(
    r"([+\-]?\d+)%\s+to\s+(Fire|Cold|Lightning)\s+and\s+(Fire|Cold|Lightning)\s+Resistances",
    re.IGNORECASE,
)

_RE_STR = re.compile(r"\+(\d+)\s+to\s+Strength", re.IGNORECASE)
_RE_DEX = re.compile(r"\+(\d+)\s+to\s+Dexterity", re.IGNORECASE)
_RE_INT = re.compile(r"\+(\d+)\s+to\s+Intelligence", re.IGNORECASE)
_RE_ALL_ATTR = re.compile(r"\+(\d+)\s+to\s+all\s+Attributes", re.IGNORECASE)
_RE_DUAL_ATTR = re.compile(
    r"\+(\d+)\s+to\s+(Strength|Dexterity|Intelligence)\s+and\s+(Strength|Dexterity|Intelligence)",
    re.IGNORECASE,
)

_RE_MS = re.compile(r"(\d+)%\s+increased\s+Movement\s+Speed", re.IGNORECASE)
_RE_AS = re.compile(r"(\d+)%\s+increased\s+Attack\s+Speed", re.IGNORECASE)
_RE_SPIRIT = re.compile(r"\+(\d+)\s+to\s+Spirit", re.IGNORECASE)

# Normalized "1 good roll" scale for high-impact PoE 2 extra stats (inspired by Exile Advisor)
STAT_NORMS: dict[str, float] = {
    "life_pct": 8.0,
    "skill_speed": 8.0,
    "max_res": 3.0,
    "extra_gain": 15.0,
    "life_recoup": 10.0,
    "life_on_kill": 20.0,
    "mana_on_kill": 12.0,
    "life_regen": 15.0,
    "mana_regen": 40.0,
    "block": 10.0,
    "spell_damage": 60.0,
    "cast_speed": 20.0,
    "minion_damage": 50.0,
    "attack_damage": 35.0,
    "elem_damage": 35.0,
    "crit_damage": 30.0,
    "es_pct": 30.0,
    "global_def_pct": 25.0,
}

_EXTRA_STAT_PATTERNS: list[tuple[re.Pattern, str, float]] = [
    (re.compile(r"(\d+)%\s+increased\s+maximum\s+Life", re.IGNORECASE), "life_pct", 1.0),
    (re.compile(r"(\d+)%\s+increased\s+Skill\s+Speed", re.IGNORECASE), "skill_speed", 1.0),
    (re.compile(r"\+(\d+)%\s+to\s+all\s+maximum\s+Resistances", re.IGNORECASE), "max_res", 3.0),
    (re.compile(r"\+(\d+)%\s+to\s+maximum\s+(?:Fire|Cold|Lightning)\s+Resistance", re.IGNORECASE), "max_res", 1.0),
    (re.compile(r"Gain\s+(\d+)%\s+of\s+(?:Elemental|Physical|Fire|Cold|Lightning|)?\s*Damage\s+as\s+Extra\s+(?:Fire|Cold|Lightning|Chaos|Elemental)\s+Damage", re.IGNORECASE), "extra_gain", 1.0),
    (re.compile(r"(\d+)%\s+of\s+Damage\s+taken\s+Recouped\s+as\s+Life", re.IGNORECASE), "life_recoup", 1.0),
    (re.compile(r"Gain\s+(\d+)\s+Life\s+per\s+enemy\s+killed", re.IGNORECASE), "life_on_kill", 1.0),
    (re.compile(r"Gain\s+(\d+)\s+Mana\s+per\s+enemy\s+killed", re.IGNORECASE), "mana_on_kill", 1.0),
    (re.compile(r"(\d+(?:\.\d+)?)\s+Life\s+Regeneration\s+per\s+second", re.IGNORECASE), "life_regen", 1.0),
    (re.compile(r"(\d+)%\s+increased\s+Mana\s+Regeneration\s+Rate", re.IGNORECASE), "mana_regen", 1.0),
    (re.compile(r"\+(\d+)%\s+to\s+Block\s+chance", re.IGNORECASE), "block", 1.0),
    (re.compile(r"(\d+)%\s+(?:increased|more)\s+Spell\s+Damage", re.IGNORECASE), "spell_damage", 1.0),
    (re.compile(r"(\d+)%\s+increased\s+Cast\s+Speed", re.IGNORECASE), "cast_speed", 1.0),
    (re.compile(r"Minions\s+deal\s+(\d+)%\s+increased\s+Damage", re.IGNORECASE), "minion_damage", 1.0),
    (re.compile(r"(\d+)%\s+increased\s+(?:Attack|Projectile|Elemental\s+Damage\s+with\s+Attacks)\s+Damage", re.IGNORECASE), "attack_damage", 1.0),
    (re.compile(r"(\d+)%\s+increased\s+Elemental\s+Damage\b", re.IGNORECASE), "elem_damage", 1.0),
    (re.compile(r"\+?(\d+)%\s+(?:increased|to)\s+Critical\s+Damage\s+Bonus", re.IGNORECASE), "crit_damage", 1.0),
    (re.compile(r"(\d+)%\s+increased\s+maximum\s+Energy\s+Shield", re.IGNORECASE), "es_pct", 1.0),
    (re.compile(r"(\d+)%\s+increased\s+Global\s+Defences", re.IGNORECASE), "global_def_pct", 1.0),
]

_KNOWN_OTHER_RE = re.compile(
    r"(?:to\s+maximum\s+Mana|Accuracy\s+Rating|Critical\s+(?:Hit|Strike)\s+Chance|Physical\s+Damage|"
    r"Adds\s+\d+\s+to\s+\d+|Leech|Electrocute|Level\s+of\s+all|Rarity\s+of\s+Items|"
    r"increased\s+(?:Armour|Evasion|Energy\s+Shield|Stun|Light\s+Radius|Charges|Flask|Charm|Spirit)|"
    r"reduced\s+(?:Attribute|Flask|Charges|Duration)|to\s+(?:Armour|Evasion|Energy\s+Shield|Stun\s+Threshold)|"
    r"Has\s+\d+\s+Charm\s+Slot|Grants\s+Skill:|Recovers\s+\d+|Consumes\s+\d+|Lasts\s+\d+|Used\s+when)",
    re.IGNORECASE,
)

_TWO_HAND_CLASSES = {
    "two hand maces",
    "two hand mace",
    "two hand swords",
    "two hand sword",
    "two hand axes",
    "two hand axe",
    "quarterstaves",
    "quarterstaff",
    "warstaves",
    "warstaff",
    "crossbows",
    "crossbow",
    "bows",
    "bow",
    "staves",
    "staff",
    "talismans",
    "talisman",
}

_ONE_HAND_CLASSES = {
    "one hand maces",
    "one hand mace",
    "one hand swords",
    "one hand sword",
    "one hand axes",
    "one hand axe",
    "spears",
    "spear",
    "flails",
    "flail",
    "claws",
    "claw",
    "daggers",
    "dagger",
    "wands",
    "wand",
    "sceptres",
    "sceptre",
    "traps",
    "trap",
    "fishing rods",
    "fishing rod",
}

_WEAPON_CLASSES = _TWO_HAND_CLASSES | _ONE_HAND_CLASSES

_OFFHAND_CLASSES = {
    "shields",
    "shield",
    "tower shields",
    "tower shield",
    "crest shields",
    "crest shield",
    "targes",
    "targe",
    "bucklers",
    "buckler",
    "foci",
    "focus",
    "quivers",
    "quiver",
}


def is_weapon_class(item_class: str) -> bool:
    return item_class.strip().lower() in _WEAPON_CLASSES


def is_two_handed_weapon(item_class: str) -> bool:
    return item_class.strip().lower() in _TWO_HAND_CLASSES


def is_offhand_class(item_class: str) -> bool:
    cls = item_class.strip().lower()
    return cls in _OFFHAND_CLASSES or cls.endswith(" shield") or cls.endswith(" shields")


def map_item_class_to_slot(item_class: str) -> Optional[str]:
    """Map a PoE 2 Item Class string to one of our canonical equipment slots."""
    cls = item_class.strip().lower()
    if cls in _WEAPON_CLASSES:
        return "Weapon 1"
    if is_offhand_class(cls):
        return "Weapon 2"
    if cls in ("helmets", "helmet"):
        return "Helmet"
    if cls in ("body armours", "body armour"):
        return "Body Armour"
    if cls in ("gloves",):
        return "Gloves"
    if cls in ("boots",):
        return "Boots"
    if cls in ("amulets", "amulet"):
        return "Amulet"
    if cls in ("rings", "ring"):
        return "Ring 1"
    if cls in ("belts", "belt"):
        return "Belt"
    if cls in ("life flasks", "life flask"):
        return "Life Flask"
    if cls in ("mana flasks", "mana flask"):
        return "Mana Flask"
    if cls in ("charms", "charm"):
        return "Charm 1"
    return None


def extract_item_stats(item: ParsedItem) -> ExtractedItemStats:
    """Extract numeric defensive, resistance, and attribute stats from a ParsedItem."""
    stats = ExtractedItemStats()
    if item.defenses and item.defenses.spirit:
        stats.spirit += item.defenses.spirit

    has_armour_totals = bool(
        item.defenses
        and (item.defenses.armour or item.defenses.evasion or item.defenses.energy_shield)
    )

    for mod in item.mods:
        text = mod.text
        matched = False

        if m := _RE_LIFE.search(text):
            stats.max_life += int(m.group(1))
            matched = True
        if m := _RE_DUAL_RES.search(text):
            val = int(m.group(1))
            for elem in (m.group(2).lower(), m.group(3).lower()):
                if elem == "fire":
                    stats.fire_res += val
                elif elem == "cold":
                    stats.cold_res += val
                elif elem == "lightning":
                    stats.lightning_res += val
            matched = True
        elif m := _RE_ALL_ELE_RES.search(text):
            val = int(m.group(1))
            stats.fire_res += val
            stats.cold_res += val
            stats.lightning_res += val
            matched = True
        else:
            if m := _RE_FIRE_RES.search(text):
                stats.fire_res += int(m.group(1))
                matched = True
            if m := _RE_COLD_RES.search(text):
                stats.cold_res += int(m.group(1))
                matched = True
            if m := _RE_LIGHT_RES.search(text):
                stats.lightning_res += int(m.group(1))
                matched = True
            if m := _RE_CHAOS_RES.search(text):
                stats.chaos_res += int(m.group(1))
                matched = True

        if m := _RE_DUAL_ATTR.search(text):
            val = int(m.group(1))
            for attr in (m.group(2).lower(), m.group(3).lower()):
                if attr == "strength":
                    stats.str_bonus += val
                elif attr == "dexterity":
                    stats.dex_bonus += val
                elif attr == "intelligence":
                    stats.int_bonus += val
            matched = True
        elif m := _RE_ALL_ATTR.search(text):
            val = int(m.group(1))
            stats.str_bonus += val
            stats.dex_bonus += val
            stats.int_bonus += val
            matched = True
        else:
            if m := _RE_STR.search(text):
                stats.str_bonus += int(m.group(1))
                matched = True
            if m := _RE_DEX.search(text):
                stats.dex_bonus += int(m.group(1))
                matched = True
            if m := _RE_INT.search(text):
                stats.int_bonus += int(m.group(1))
                matched = True

        if m := _RE_MS.search(text):
            stats.movement_speed += int(m.group(1))
            matched = True
        if m := _RE_AS.search(text):
            stats.attack_speed_pct += int(m.group(1))
            matched = True
        if m := _RE_SPIRIT.search(text):
            stats.spirit += int(m.group(1))
            matched = True

        for pat, key, mult in _EXTRA_STAT_PATTERNS:
            if em := pat.search(text):
                # Anti double-counting: skip local es_pct if armour totals already include it
                if key == "es_pct" and has_armour_totals:
                    matched = True
                    continue
                val = float(em.group(1)) * mult
                stats.extra_stats[key] = round(stats.extra_stats.get(key, 0.0) + val, 2)
                matched = True

        if not matched and not _KNOWN_OTHER_RE.search(text):
            stats.unknown_mods.append(text)

    return stats
