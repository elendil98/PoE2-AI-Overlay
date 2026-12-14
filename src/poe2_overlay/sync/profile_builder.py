"""One-time build profile synthesizer (Gemini AI with zero-token local heuristic fallback)."""

from __future__ import annotations

import json
import logging
from typing import Optional

from poe2_overlay.core.item_parser import parse_poe2_item
from poe2_overlay.core.models import (
    BuildProfile,
    CharacterSummary,
    EquippedGearState,
    WeaponConstraints,
)
from poe2_overlay.sync.pob_importer import BuildImportResult

logger = logging.getLogger(__name__)

_CASTER_CLASSES = ["Wands", "Sceptres", "Staves", "Foci", "Focus"]
_RANGED_CLASSES = ["Bows", "Crossbows", "Quivers", "Traps"]
_MELEE_2H_CLASSES = ["Two Hand Maces", "Two Hand Swords", "Two Hand Axes", "Quarterstaves"]
_MELEE_1H_CLASSES = ["One Hand Maces", "One Hand Swords", "One Hand Axes", "Spears", "Flails", "Claws", "Daggers", "Talismans"]


def build_heuristic_profile(
    character: CharacterSummary,
    gear: EquippedGearState,
) -> BuildProfile:
    """Build a solid, zero-token BuildProfile from class, ascendancy, skills, and equipped weapon."""
    cls_lower = f"{character.char_class} {character.ascendancy}".lower()
    skills_lower = " ".join(character.skills).lower()

    w1 = gear.slots.get("Weapon 1")
    w1_class = w1.item.item_class if w1 else ""

    # Determine archetype & weapon constraints
    if any(k in cls_lower for k in ("sorceress", "witch", "stormweaver", "chronomancer", "infernalist", "blood mage")):
        archetype = f"Spell / Caster {character.ascendancy or character.char_class}"
        constraints = WeaponConstraints(
            allowed_classes=_CASTER_CLASSES,
            rejected_classes=_MELEE_2H_CLASSES + _RANGED_CLASSES,
        )
        weights = {
            "spell_damage": 1.0,
            "cast_speed": 0.85,
            "spell_skill_levels": 1.0,
            "energy_shield": 0.85,
            "max_life": 0.65,
            "mana": 0.70,
            "spirit": 0.75,
            "fire_res": 0.70,
            "cold_res": 0.70,
            "lightning_res": 0.70,
            "chaos_res": 0.75,
            "movement_speed": 0.90,
        }
    elif any(k in cls_lower for k in ("ranger", "mercenary", "deadeye", "pathfinder", "witchhunter", "gemling")):
        archetype = f"Ranged Attack {character.ascendancy or character.char_class}"
        constraints = WeaponConstraints(
            allowed_classes=_RANGED_CLASSES,
            rejected_classes=_CASTER_CLASSES + _MELEE_2H_CLASSES,
        )
        weights = {
            "weapon_pdps": 1.0,
            "weapon_edps": 0.90,
            "attack_speed": 0.85,
            "max_life": 0.80,
            "evasion": 0.75,
            "fire_res": 0.70,
            "cold_res": 0.70,
            "lightning_res": 0.70,
            "chaos_res": 0.75,
            "movement_speed": 0.95,
        }
    else:
        # Melee default (Duelist / Master at Arms / Warrior / Monk / Stormlord 2H)
        is_lightning = "lightning" in skills_lower or "storm" in skills_lower or "electrocute" in skills_lower or "master at arms" in cls_lower
        archetype = (
            f"2H Melee Phys/Lightning ({character.ascendancy or character.char_class})"
            if is_lightning
            else f"Melee Physical ({character.ascendancy or character.char_class})"
        )
        allowed = list(_MELEE_2H_CLASSES)
        if w1_class and w1_class not in allowed:
            allowed.insert(0, w1_class)
        constraints = WeaponConstraints(
            allowed_classes=allowed,
            rejected_classes=_CASTER_CLASSES + _RANGED_CLASSES,
        )
        weights = {
            "weapon_pdps": 1.0,
            "weapon_lightning_dps": 0.95 if is_lightning else 0.55,
            "attack_speed": 0.85,
            "electrocute_buildup": 0.70 if is_lightning else 0.25,
            "melee_skill_levels": 0.95,
            "max_life": 0.85,
            "evasion": 0.65,
            "armour": 0.45,
            "fire_res": 0.70,
            "cold_res": 0.70,
            "lightning_res": 0.70,
            "chaos_res": 0.75,
            "movement_speed": 0.90,
        }

    char_copy = character.model_copy(update={"archetype": character.archetype or archetype})
    return BuildProfile(
        character=char_copy,
        weapon_constraints=constraints,
        stat_weights=weights,
        ai_synthesized=False,
    )


def synthesize_profile_with_gemini(
    base_profile: BuildProfile,
    gear: EquippedGearState,
    api_key: str,
    model_name: str = "gemini-3.5-flash-lite",
) -> BuildProfile:
    """One-time compact Gemini API call to tailor stat_weights and archetype to the imported build."""
    if not api_key:
        return base_profile

    try:
        from google import genai
        from google.genai import types
    except Exception as exc:
        logger.warning("google-genai not available: %s", exc)
        return base_profile

    gear_summary = {
        slot: {
            "cls": eq.item.item_class,
            "name": eq.item.display_title,
            "ilvl": eq.item.item_level,
            "dps": eq.item.weapon.total_dps if eq.item.weapon else None,
        }
        for slot, eq in gear.slots.items()
    }

    payload = {
        "class": base_profile.character.char_class,
        "ascendancy": base_profile.character.ascendancy,
        "level": base_profile.character.level,
        "skills": base_profile.character.skills[:12],
        "gear": gear_summary,
    }

    prompt = (
        "You are a Path of Exile 2 build analyst. Given this compact character snapshot, "
        "return strictly valid JSON with keys: "
        '"archetype" (short string, max 6 words), '
        '"allowed_weapon_classes" (list of PoE2 weapon item classes), '
        '"rejected_weapon_classes" (list of incompatible PoE2 weapon classes), '
        '"stat_weights" (object mapping stat names like weapon_pdps, weapon_lightning_dps, '
        "attack_speed, electrocute_buildup, max_life, evasion, armour, energy_shield, "
        "fire_res, cold_res, lightning_res, chaos_res, movement_speed, melee_skill_levels "
        "to floats 0.0-1.0), "
        '"upgrade_notes" (list of 2 concise actionable upgrade tips in English).\n'
        f"Snapshot: {json.dumps(payload, separators=(',', ':'))}"
    )

    try:
        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                thinking_config=types.ThinkingConfig(thinking_level="MINIMAL"),
                temperature=0.2,
                max_output_tokens=450,
            ),
        )
        data = json.loads(response.text or "{}")
        if isinstance(data.get("archetype"), str) and data["archetype"].strip():
            base_profile.character.archetype = data["archetype"].strip()
        if isinstance(data.get("allowed_weapon_classes"), list) and data["allowed_weapon_classes"]:
            base_profile.weapon_constraints.allowed_classes = [
                str(x) for x in data["allowed_weapon_classes"]
            ]
        if isinstance(data.get("rejected_weapon_classes"), list) and data["rejected_weapon_classes"]:
            base_profile.weapon_constraints.rejected_classes = [
                str(x) for x in data["rejected_weapon_classes"]
            ]
        if isinstance(data.get("stat_weights"), dict) and data["stat_weights"]:
            cleaned_weights: dict[str, float] = {}
            for k, v in data["stat_weights"].items():
                try:
                    cleaned_weights[str(k)] = max(0.0, min(1.0, float(v)))
                except (TypeError, ValueError):
                    pass
            if cleaned_weights:
                base_profile.stat_weights = cleaned_weights
        if isinstance(data.get("upgrade_notes"), list):
            ai_notes = [str(n).strip() for n in data["upgrade_notes"] if str(n).strip()]
            if ai_notes:
                base_profile.upgrade_notes = ai_notes[:3]
        base_profile.ai_synthesized = True
    except Exception as exc:
        logger.warning("Gemini profile synthesis failed (falling back to heuristic): %s", exc)

    return base_profile


def create_sample_stormlord_import() -> BuildImportResult:
    """Create a realistic Stormlord Duelist (Master at Arms) sample build for instant testing."""
    raw_items = {
        "Weapon 1": """Item Class: Two Hand Maces
Rarity: Rare
Storm Breaker
Advanced Cultist Greathammer
--------
Quality: +20% (augmented)
Physical Damage: 184-312 (augmented)
Lightning Damage: 18-114 (augmented)
Critical Hit Chance: 5.00%
Attacks per Second: 1.28 (augmented)
--------
Requirements:
Level: 72
Str: 168
--------
Sockets: S S
--------
Item Level: 79
--------
+20% increased Physical Damage (rune)
Adds 1 to 28 Lightning Damage (rune)
--------
142% increased Physical Damage
22% increased Attack Speed
+24% to Lightning Resistance
34% increased Electrocute Buildup""",
        "Helmet": """Item Class: Helmets
Rarity: Rare
Viper Crown
Expert Hunter Hood
--------
Evasion Rating: 410 (augmented)
--------
Item Level: 76
--------
+88 to maximum Life
+32% to Fire Resistance
+24% to Cold Resistance
+18 to Dexterity""",
        "Body Armour": """Item Class: Body Armours
Rarity: Rare
Gale Shroud
Expert Studded Vest
--------
Evasion Rating: 1120 (augmented)
--------
Item Level: 80
--------
+112 to maximum Life
+35% to Fire Resistance
+31% to Lightning Resistance
+22 to Strength""",
        "Gloves": """Item Class: Gloves
Rarity: Rare
Thunder Grip
Advanced Gauze Wraps
--------
Evasion Rating: 245 (augmented)
--------
Item Level: 74
--------
+68 to maximum Life
12% increased Attack Speed
+26% to Fire Resistance
+16 to Dexterity""",
        "Boots": """Item Class: Boots
Rarity: Rare
Wind Stride
Advanced Lacewood Boots
--------
Evasion Rating: 290 (augmented)
--------
Item Level: 75
--------
25% increased Movement Speed
+74 to maximum Life
+28% to Lightning Resistance""",
        "Amulet": """Item Class: Amulets
Rarity: Rare
Storm Choker
Jade Amulet
--------
Item Level: 77
--------
+18 to Dexterity (implicit)
--------
+64 to maximum Life
+14% to all Elemental Resistances
+24 to Strength
+19 to Intelligence""",
        "Ring 1": """Item Class: Rings
Rarity: Rare
Bramble Loop
Topaz Ring
--------
Item Level: 75
--------
+25% to Lightning Resistance (implicit)
--------
+62 to maximum Life
+22% to Fire Resistance
+18 to Dexterity""",
        "Ring 2": """Item Class: Rings
Rarity: Rare
Iron Coil
Iron Ring
--------
Item Level: 66
--------
+44 to maximum Life
+18% to Cold Resistance
+12 to Intelligence""",
        "Belt": """Item Class: Belts
Rarity: Rare
Dusk Buckle
Rawhide Belt
--------
Item Level: 68
--------
+58 to maximum Life
+20% to Cold Resistance
+16% to Chaos Resistance""",
    }

    parsed_items = {}
    for slot, raw in raw_items.items():
        item = parse_poe2_item(raw)
        if item is not None:
            parsed_items[slot] = item

    character = CharacterSummary(
        name="StormlordDuelist",
        char_class="Duelist",
        ascendancy="Master at Arms",
        level=82,
        archetype="2H Phys/Lightning Electrocute Duelist",
        source="sample",
        skills=[
            "Tempest Flurry",
            "Storm Wave",
            "Herald of Thunder",
            "Charged Staff",
            "Wind Dancer",
        ],
    )
    return BuildImportResult(
        character=character,
        equipped_items=parsed_items,
        sheet_res={"fire": 75, "cold": 62, "lightning": 75, "chaos": 16},
        sheet_attrs={"str": 186, "dex": 144, "int": 76},
        attr_reqs={"str": 168, "dex": 138, "int": 72},
    )
