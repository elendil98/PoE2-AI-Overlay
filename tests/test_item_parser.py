"""Unit tests for the native Path of Exile 2 clipboard item parser."""

from poe2_overlay.core.item_parser import is_poe2_item_text, parse_poe2_item
from poe2_overlay.core.models import ItemRarity, ModType

SAMPLE_2H_MACE = """Item Class: Two Hand Maces
Rarity: Rare
Storm Breaker
Advanced Cultist Greathammer
--------
Quality: +20% (augmented)
Physical Damage: 200-300 (augmented)
Lightning Damage: 20-80 (augmented)
Critical Hit Chance: 5.00%
Attacks per Second: 1.25 (augmented)
--------
Requirements:
Level: 72
Str: 168 (unmet)
--------
Sockets: S S
--------
Item Level: 79
--------
+20% increased Physical Damage (rune)
Adds 1 to 28 Lightning Damage (rune)
--------
Causes 25% increased Stun Buildup (implicit)
--------
142% increased Physical Damage
22% increased Attack Speed
+28% to Lightning Resistance
34% increased Electrocute Buildup
--------
Corrupted
"""

SAMPLE_EVASION_ARMOUR = """Item Class: Body Armours
Rarity: Rare
Gale Shroud
Expert Studded Vest
--------
Quality: +14% (augmented)
Evasion Rating: 1120 (augmented)
--------
Requirements:
Level: 75
Dex: 142
--------
Sockets: S S
--------
Item Level: 81
--------
+105 to maximum Life
+34% to Cold Resistance
+29% to Chaos Resistance
+18 to Strength
"""

SAMPLE_UNIQUE_RING = """Item Class: Rings
Rarity: Unique
Polcirkeln
Sapphire Ring
--------
Requirements:
Level: 12
--------
Item Level: 68
--------
+26% to Cold Resistance (implicit)
--------
28% increased Cold Damage
+45 to maximum Mana
+14 to Strength
Enemies Chilled by your Hits can be Shattered as though Frozen
--------
A ring forged in the eternal frost of the northern wastes,
binding winter's bite to mortal hands.
"""

SAMPLE_UNIDENTIFIED = """Item Class: Two Hand Swords
Rarity: Rare
Expert Broadsword
--------
Physical Damage: 90-150
Critical Hit Chance: 5.00%
Attacks per Second: 1.35
--------
Item Level: 78
--------
Unidentified
"""

SAMPLE_GENERIC_ELE_WEAPON = """Item Class: Quarterstaves
Rarity: Rare
Tempest Spire
Expert Gothic Quarterstaff
--------
Physical Damage: 100-200
Elemental Damage: 20-60 (augmented), 10-50 (augmented)
Attacks per Second: 1.50
--------
Item Level: 80
--------
Adds 20 to 60 Fire Damage
Adds 10 to 50 Lightning Damage
"""


def test_non_poe2_text_rejected():
    assert not is_poe2_item_text("Hello world, just normal clipboard text")
    assert parse_poe2_item("https://poe.ninja/poe2/builds") is None
    assert parse_poe2_item("") is None


def test_parse_2h_mace_with_runes_and_dps():
    item = parse_poe2_item(SAMPLE_2H_MACE)
    assert item is not None
    assert item.item_class == "Two Hand Maces"
    assert item.rarity == ItemRarity.RARE
    assert item.name == "Storm Breaker"
    assert item.base_type == "Advanced Cultist Greathammer"
    assert item.quality == 20
    assert item.item_level == 79
    assert item.sockets == 2
    assert item.corrupted is True
    assert item.unidentified is False

    assert item.requirements.level == 72
    assert item.requirements.str_req == 168

    assert item.weapon is not None
    # Phys avg = 250 * 1.25 = 312.5; Light avg = 50 * 1.25 = 62.5; Total = 375.0
    assert item.weapon.pdps == 312.5
    assert item.weapon.lightning_dps == 62.5
    assert item.weapon.edps == 62.5
    assert item.weapon.total_dps == 375.0
    assert item.weapon.critical_hit_chance == 5.0

    assert len(item.rune_mods) == 2
    assert len(item.implicit_mods) == 1
    assert len(item.explicit_mods) == 4
    assert item.mods[0].mod_type == ModType.RUNE
    assert item.mods[0].text == "+20% increased Physical Damage"


def test_parse_evasion_body_armour():
    item = parse_poe2_item(SAMPLE_EVASION_ARMOUR)
    assert item is not None
    assert item.weapon is None
    assert item.defenses is not None
    assert item.defenses.evasion == 1120
    assert item.defenses.armour == 0
    assert item.requirements.dex_req == 142
    assert len(item.explicit_mods) == 4


def test_parse_unique_filters_flavor_text():
    item = parse_poe2_item(SAMPLE_UNIQUE_RING)
    assert item is not None
    assert item.rarity == ItemRarity.UNIQUE
    assert item.name == "Polcirkeln"
    assert item.base_type == "Sapphire Ring"
    assert len(item.implicit_mods) == 1
    assert len(item.explicit_mods) == 4
    # Lore text should NOT be included in mods
    assert all("northern wastes" not in m.text for m in item.mods)


def test_parse_unidentified_item():
    item = parse_poe2_item(SAMPLE_UNIDENTIFIED)
    assert item is not None
    assert item.unidentified is True
    assert item.name == "Expert Broadsword"
    assert item.base_type == "Expert Broadsword"
    assert item.weapon is not None
    assert item.weapon.pdps == 162.0


def test_parse_generic_elemental_damage_line():
    item = parse_poe2_item(SAMPLE_GENERIC_ELE_WEAPON)
    assert item is not None
    assert item.weapon is not None
    # Phys avg = 150 * 1.5 = 225.0; Ele avg = (40 + 30) * 1.5 = 105.0
    assert item.weapon.pdps == 225.0
    assert item.weapon.edps == 105.0
    assert item.weapon.total_dps == 330.0


def test_parse_unusable_item_warning_stripped():
    raw = """Item Class: Two Hand Swords
Rarity: Rare
--------
You cannot use this item. Its stats will be ignored
--------
Behemoth Needle
Flourished Longsword
--------
Physical Damage: 81-109
Attacks per Second: 1.20
--------
Item Level: 34
--------
81% increased Physical Damage
+2 to Level of all Melee Skills
--------
Corrupted
"""
    item = parse_poe2_item(raw)
    assert item is not None
    assert item.name == "Behemoth Needle"
    assert item.base_type == "Flourished Longsword"
    assert len(item.mods) == 2
    assert all("Behemoth Needle" not in m.text for m in item.mods)
    assert all("You cannot use" not in m.text for m in item.mods)
    assert item.corrupted is True
