"""Fast deterministic stat extraction and canonical slot mapping for PoE 2 items."""

from __future__ import annotations

import re

from poe2_overlay.core.item_parser import sanitize_poe2_line
from poe2_overlay.core.item_taxonomy import (
    is_offhand_class,
    is_two_handed_weapon,
    is_weapon_class,
    map_item_class_to_slot,
)
from poe2_overlay.core.models import ExtractedItemStats, ParsedItem

__all__ = [
    "STAT_NORMS",
    "extract_item_stats",
    "is_offhand_class",
    "is_two_handed_weapon",
    "is_weapon_class",
    "map_item_class_to_slot",
    "to_mod_signature",
]

_RE_NUM_TOKEN = re.compile(r"[+-]?\d+(?:\.\d+)?")


def to_mod_signature(text: str) -> tuple[str, list[float]]:
    """Convert any PoE 2 mod line into a canonical O(1) placeholder signature + numeric values.

    Example: '+32(30-35)% of Armour also applies to Elemental Damage'
          -> ('#% of armour also applies to elemental damage', [32.0])
    """
    clean = sanitize_poe2_line(text)
    vals: list[float] = []

    def _repl(m: re.Match[str]) -> str:
        vals.append(float(m.group(0)))
        return "#"

    sig = _RE_NUM_TOKEN.sub(_repl, clean).lower().strip()
    return sig, vals


# O(1) canonical signature -> (target_field_or_extra_key, scale_multiplier)
# Target keys starting with "core:" map directly onto ExtractedItemStats fields;
# all other keys accumulate into ExtractedItemStats.extra_stats.
_SIGNATURE_TABLE: dict[str, list[tuple[str, float]]] = {
    # Core Life / Res / Attributes / Speed / Spirit
    "# to maximum life": [("core:max_life", 1.0)],
    "#% to fire resistance": [("core:fire_res", 1.0)],
    "#% to cold resistance": [("core:cold_res", 1.0)],
    "#% to lightning resistance": [("core:lightning_res", 1.0)],
    "#% to chaos resistance": [("core:chaos_res", 1.0)],
    "#% to all elemental resistances": [("core:fire_res", 1.0), ("core:cold_res", 1.0), ("core:lightning_res", 1.0)],
    "#% to fire and cold resistances": [("core:fire_res", 1.0), ("core:cold_res", 1.0)],
    "#% to fire and lightning resistances": [("core:fire_res", 1.0), ("core:lightning_res", 1.0)],
    "#% to cold and lightning resistances": [("core:cold_res", 1.0), ("core:lightning_res", 1.0)],
    "# to strength": [("core:str_bonus", 1.0)],
    "# to dexterity": [("core:dex_bonus", 1.0)],
    "# to intelligence": [("core:int_bonus", 1.0)],
    "# to all attributes": [("core:str_bonus", 1.0), ("core:dex_bonus", 1.0), ("core:int_bonus", 1.0)],
    "# to strength and dexterity": [("core:str_bonus", 1.0), ("core:dex_bonus", 1.0)],
    "# to strength and intelligence": [("core:str_bonus", 1.0), ("core:int_bonus", 1.0)],
    "# to dexterity and intelligence": [("core:dex_bonus", 1.0), ("core:int_bonus", 1.0)],
    "#% increased movement speed": [("core:movement_speed", 1.0)],
    "#% increased attack speed": [("core:attack_speed_pct", 1.0)],
    "# to spirit": [("core:spirit", 1.0)],
    # Normalized high-impact PoE 2 extra stats
    "#% increased maximum life": [("life_pct", 1.0)],
    "#% increased skill speed": [("skill_speed", 1.0)],
    "#% to all maximum resistances": [("max_res", 3.0)],
    "#% to maximum fire resistance": [("max_res", 1.0)],
    "#% to maximum cold resistance": [("max_res", 1.0)],
    "#% to maximum lightning resistance": [("max_res", 1.0)],
    "#% of damage taken recouped as life": [("life_recoup", 1.0)],
    "gain # life per enemy killed": [("life_on_kill", 1.0)],
    "gain # mana per enemy killed": [("mana_on_kill", 1.0)],
    "# life regeneration per second": [("life_regen", 1.0)],
    "#% increased mana regeneration rate": [("mana_regen", 1.0)],
    "#% to block chance": [("block", 1.0)],
    "#% increased spell damage": [("spell_damage", 1.0)],
    "#% more spell damage": [("spell_damage", 1.25)],
    "#% increased cast speed": [("cast_speed", 1.0)],
    "minions deal #% increased damage": [("minion_damage", 1.0)],
    "#% increased attack damage": [("attack_damage", 1.0)],
    "#% increased projectile damage": [("attack_damage", 1.0)],
    "#% increased elemental damage with attacks": [("attack_damage", 1.0)],
    "#% increased elemental damage": [("elem_damage", 1.0)],
    "#% increased critical damage bonus": [("crit_damage", 1.0)],
    "#% to critical damage bonus": [("crit_damage", 1.0)],
    "#% increased critical damage bonus for attacks": [("crit_damage", 1.0)],
    "#% increased critical damage bonus for spells": [("crit_damage", 1.0)],
    "#% increased maximum energy shield": [("es_pct", 1.0)],
    "#% increased global defences": [("global_def_pct", 1.0)],
    "#% of armour also applies to elemental damage": [("armour_to_ele", 1.0)],
}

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
    "armour_to_ele": 30.0,
}

_EXTRA_STAT_PATTERNS: list[tuple[re.Pattern[str], str, float]] = [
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
    (re.compile(r"\+?(\d+)%\s+of\s+Armour\s+also\s+applies\s+to\s+Elemental\s+Damage", re.IGNORECASE), "armour_to_ele", 1.0),
]

_KNOWN_OTHER_RE = re.compile(
    r"(?:to\s+maximum\s+Mana|Accuracy\s+Rating|Critical\s+(?:Hit|Strike)\s+Chance|Physical\s+Damage|"
    r"Adds\s+\d+\s+to\s+\d+|Leech|Electrocute|Level\s+of\s+all|Rarity\s+of\s+Items|"
    r"increased\s+(?:Armour|Evasion|Energy\s+Shield|Stun|Light\s+Radius|Charges|Flask|Charm|Spirit)|"
    r"reduced\s+(?:Attribute|Flask|Charges|Duration)|to\s+(?:Armour|Evasion|Energy\s+Shield|Stun\s+Threshold)|"
    r"Has\s+\d+\s+Charm\s+Slot|Grants\s+Skill:|Recovers\s+\d+|Consumes\s+\d+|Lasts\s+\d+|Used\s+when)",
    re.IGNORECASE,
)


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
        text = sanitize_poe2_line(mod.text)
        sig, vals = to_mod_signature(text)
        matched = False

        # Fast O(1) canonical signature lookup (zero regex overhead, immune to sign/tag variations)
        if sig in _SIGNATURE_TABLE and vals:
            v0 = vals[0]
            for target, mult in _SIGNATURE_TABLE[sig]:
                if target.startswith("core:"):
                    field_name = target[5:]
                    setattr(stats, field_name, getattr(stats, field_name) + int(round(v0 * mult)))
                elif target == "es_pct" and has_armour_totals:
                    pass  # Anti double-counting
                else:
                    stats.extra_stats[target] = round(stats.extra_stats.get(target, 0.0) + v0 * mult, 2)
            matched = True

        # Fallback regexes only for compound/multi-clause lines not matched by exact O(1) signature
        if not matched:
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
                    if key == "es_pct" and has_armour_totals:
                        matched = True
                        continue
                    extra_val = float(em.group(1)) * mult
                    stats.extra_stats[key] = round(stats.extra_stats.get(key, 0.0) + extra_val, 2)
                    matched = True

        if not matched and not _KNOWN_OTHER_RE.search(text):
            stats.unknown_mods.append(text)

    return stats
