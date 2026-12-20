"""Single Source of Truth for Path of Exile 2 item classes, slot mapping, sockets, quality & runes."""

from __future__ import annotations

from typing import Optional

# Canonical display names (used for BuildProfile constraints & UI)
TWO_HAND_DISPLAY: list[str] = [
    "Two Hand Swords",
    "Two Hand Maces",
    "Two Hand Axes",
    "Quarterstaves",
    "Talismans",
]
ONE_HAND_DISPLAY: list[str] = [
    "One Hand Swords",
    "One Hand Maces",
    "One Hand Axes",
    "Spears",
    "Flails",
    "Claws",
    "Daggers",
    "Traps",
]
RANGED_DISPLAY: list[str] = ["Bows", "Crossbows", "Quivers"]
CASTER_DISPLAY: list[str] = ["Wands", "Sceptres", "Staves", "Foci", "Focus"]
SHIELD_DISPLAY: list[str] = ["Shields", "Tower Shields", "Crest Shields", "Targes", "Bucklers"]

# Lowercase lookup sets (singular + plural forms)
TWO_HAND_CLASSES: frozenset[str] = frozenset({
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
})

ONE_HAND_CLASSES: frozenset[str] = frozenset({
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
})

WEAPON_CLASSES: frozenset[str] = TWO_HAND_CLASSES | ONE_HAND_CLASSES
CASTER_WEAPON_CLASSES: frozenset[str] = frozenset({"wands", "wand", "sceptres", "sceptre", "staves", "staff"})

OFFHAND_CLASSES: frozenset[str] = frozenset({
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
})

_SOCKETABLE_ARMOUR_KEYWORDS = (
    "body",
    "helmet",
    "glove",
    "boot",
    "shield",
    "targe",
    "buckler",
    "foci",
    "focus",
)

RES_RUNE_MAP: dict[str, str] = {
    "fire": "Desert Rune (+12% Fire Res)",
    "cold": "Glacial Rune (+12% Cold Res)",
    "lightning": "Storm Rune (+12% Lightning Res)",
}


def is_weapon_class(item_class: str) -> bool:
    return item_class.strip().lower() in WEAPON_CLASSES


def is_two_handed_weapon(item_class: str) -> bool:
    return item_class.strip().lower() in TWO_HAND_CLASSES


def is_caster_weapon(item_class: str) -> bool:
    return item_class.strip().lower() in CASTER_WEAPON_CLASSES


def is_offhand_class(item_class: str) -> bool:
    cls = item_class.strip().lower()
    return cls in OFFHAND_CLASSES or cls.endswith(" shield") or cls.endswith(" shields")


def is_socketable_armour(item_class: str) -> bool:
    cls = item_class.strip().lower()
    return any(k in cls for k in _SOCKETABLE_ARMOUR_KEYWORDS)


def max_rune_sockets(item_class: str) -> int:
    """Return maximum PoE 2 Rune sockets for an item class."""
    cls = item_class.strip().lower()
    if is_two_handed_weapon(cls) or "body" in cls:
        return 2
    if is_weapon_class(cls) or is_socketable_armour(cls):
        return 1
    return 0


def can_apply_quality(item_class: str) -> bool:
    cls = item_class.strip().lower()
    return is_weapon_class(cls) or is_socketable_armour(cls) or "flask" in cls


def recommend_best_rune(item_class: str, res_gaps: Optional[dict[str, int]] = None) -> str:
    """Recommend the highest-impact PoE 2 Rune for an item class given live resistance gaps."""
    if max_rune_sockets(item_class) <= 0:
        return ""
    if is_weapon_class(item_class):
        return "Iron Rune (+20% Phys) or Storm Rune (Lightning)"
    if res_gaps:
        worst = min(("fire", "cold", "lightning"), key=lambda e: res_gaps.get(e, 0))
        if res_gaps.get(worst, 0) < 0:
            return RES_RUNE_MAP[worst]
    return "Iron Rune (+20% Armour/Evasion)"


def map_item_class_to_slot(item_class: str) -> Optional[str]:
    """Map a PoE 2 Item Class string to one of our canonical equipment slots."""
    cls = item_class.strip().lower()
    if cls in WEAPON_CLASSES:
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
