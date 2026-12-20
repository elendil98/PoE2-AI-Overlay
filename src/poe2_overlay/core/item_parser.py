"""Native Path of Exile 2 clipboard item parser."""

from __future__ import annotations

import hashlib
import re
from typing import Optional

from poe2_overlay.core.dps_calc import compute_weapon_dps
from poe2_overlay.core.models import (
    DamageRange,
    DefenseStats,
    ItemMod,
    ItemRarity,
    ItemRequirements,
    ModType,
    ParsedItem,
    WeaponStats,
)

SECTION_SEP = "--------"

_RE_QUALITY = re.compile(r"^Quality:\s*\+?(\d+)%")
_RE_ILVL = re.compile(r"^Item Level:\s*(\d+)")
_RE_SOCKETS = re.compile(r"^Sockets:\s*(.+)$")
_RE_DMG_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")
_RE_FLOAT = re.compile(r"(\d+(?:\.\d+)?)")
_RE_INT = re.compile(r"(\d+)")
# PoE 2 advanced mod header e.g. '{ Prefix Modifier "Vicious" (Tier: 5) — ... }' or '{ Unique Modifier — Life }'
_RE_ADV_MOD_HEADER = re.compile(
    r"^\{\s*(Prefix|Suffix|Implicit|Unique|Rune|Enchant|Crafted|Fractured|Desecrated)\s+Modifier\b.*?\}$",
    re.IGNORECASE,
)
# Strips roll ranges like '61(60-70)' -> '61', '70(68-74)%' -> '70%', '2,30(2,00-2,50)' -> '2,30'
_RE_ROLL_RANGE = re.compile(r"(\d+(?:[.,]\d+)?)\(\d+(?:[.,]\d+)?-\d+(?:[.,]\d+)?\)")
# Strips inline PoE 2 formatting tags that appear inside stat/property/mod lines
_RE_INLINE_TAGS = re.compile(
    r"\s*\((?:augmented|unmet|unscalable value|scourge|bonded|mutated|sanctified)\)",
    re.IGNORECASE,
)
# Normalizes European decimal commas like '2,30' -> '2.30' (never touches thousands like '1,250' followed by 3 digits)
_RE_EU_DECIMAL = re.compile(r"(?<=\d),(?=\d{1,2}(?!\d))")
_RE_MULTI_SPACE = re.compile(r"[ \t]{2,}")

_MOD_TAG_PATTERNS: list[tuple[re.Pattern[str], ModType]] = [
    (re.compile(r"\s*\(implicit\)\s*$", re.IGNORECASE), ModType.IMPLICIT),
    (re.compile(r"\s*\(rune\)\s*$", re.IGNORECASE), ModType.RUNE),
    (re.compile(r"\s*\(enchant\)\s*$", re.IGNORECASE), ModType.ENCHANT),
    (re.compile(r"\s*\(fractured\)\s*$", re.IGNORECASE), ModType.FRACTURED),
    (re.compile(r"\s*\(desecrated\)\s*$", re.IGNORECASE), ModType.DESECRATED),
    (re.compile(r"\s*\(crafted\)\s*$", re.IGNORECASE), ModType.CRAFTED),
]

_FLAG_LINES = {"corrupted", "unidentified", "mirrored", "split"}

_NOTE_PREFIXES = (
    "Note:",
    "Place into ",
    "Right click ",
    "Left click ",
    "Shift click ",
    "Can only be ",
    "Cannot be ",
)


def normalize_clipboard_text(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def compute_item_hash(normalized_text: str) -> str:
    return hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()[:16]


def is_poe2_item_text(text: str) -> bool:
    """Fast O(1) pre-filter to reject non-PoE2 clipboard content."""
    if not text or len(text) < 25:
        return False
    cleaned = text.lstrip()
    return cleaned.startswith("Item Class:") and "Rarity:" in cleaned[:220]


def _parse_rarity(value: str) -> ItemRarity:
    val = value.strip().lower()
    for rarity in ItemRarity:
        if rarity.value.lower() == val:
            return rarity
    return ItemRarity.UNKNOWN


def _extract_first_range(line: str) -> Optional[DamageRange]:
    m = _RE_DMG_RANGE.search(line)
    if not m:
        return None
    return DamageRange(min_dmg=float(m.group(1)), max_dmg=float(m.group(2)))


def _extract_first_float(line: str) -> Optional[float]:
    m = _RE_FLOAT.search(line)
    return float(m.group(1)) if m else None


def _extract_first_int(line: str) -> int:
    m = _RE_INT.search(line)
    return int(m.group(1)) if m else 0


def _looks_like_flavor_text(lines: list[str]) -> bool:
    """Heuristic to skip Unique item lore/flavor text blocks."""
    if not lines:
        return False
    # Flavor text rarely contains numeric stat modifiers or PoE mod tags.
    for line in lines:
        if any(p.search(line) for p, _ in _MOD_TAG_PATTERNS):
            return False
        if re.search(r"[+\-]?\d+%?", line):
            return False
    return True


def sanitize_poe2_line(text: str) -> str:
    """Single canonical sanitizer for PoE 2 clipboard lines (strips inline tags, roll ranges, EU commas)."""
    if not text:
        return ""
    cleaned = text.replace("\u200b", "").replace("\ufeff", "")
    cleaned = _RE_ROLL_RANGE.sub(r"\1", cleaned)
    cleaned = _RE_INLINE_TAGS.sub("", cleaned)
    cleaned = _RE_EU_DECIMAL.sub(".", cleaned)
    cleaned = _RE_MULTI_SPACE.sub(" ", cleaned)
    return cleaned.strip()


def _clean_roll_ranges(text: str) -> str:
    return sanitize_poe2_line(text)


def _parse_mod_line(
    line: str,
    tier: Optional[int] = None,
    affix_kind: Optional[str] = None,
    default_mod_type: ModType = ModType.EXPLICIT,
) -> ItemMod:
    for pattern, mod_type in _MOD_TAG_PATTERNS:
        if pattern.search(line):
            clean = _clean_roll_ranges(pattern.sub("", line).strip())
            return ItemMod(
                text=clean,
                mod_type=mod_type,
                tier=tier,
                affix_kind=affix_kind,
            )
    return ItemMod(
        text=_clean_roll_ranges(line.strip()),
        mod_type=default_mod_type,
        tier=tier,
        affix_kind=affix_kind,
    )


def parse_poe2_item(raw_text: str) -> Optional[ParsedItem]:
    """Parse Path of Exile 2 Ctrl+C clipboard text into a structured ParsedItem."""
    normalized = normalize_clipboard_text(raw_text)
    if not is_poe2_item_text(normalized):
        return None

    sections = [
        [line.strip() for line in sec.split("\n") if line.strip()]
        for sec in normalized.split(SECTION_SEP)
    ]
    sections = [sec for sec in sections if sec]
    if not sections:
        return None

    # Strip PoE 2's "You cannot use this item. Its stats will be ignored" warning
    # which can appear inside Section 0 or as a standalone section before the item name.
    cleaned_sections: list[list[str]] = []
    for sec in sections:
        filtered = [
            ln
            for ln in sec
            if not ln.lower().startswith("you cannot use this item")
        ]
        if filtered:
            cleaned_sections.append(filtered)
    sections = cleaned_sections
    if not sections:
        return None

    # --- Section 0: Header ---
    header = sections[0]
    item_class = ""
    rarity = ItemRarity.UNKNOWN
    title_lines: list[str] = []
    body_start_idx = 1

    for line in header:
        if line.startswith("Item Class:"):
            item_class = line.split(":", 1)[1].strip()
        elif line.startswith("Rarity:"):
            rarity = _parse_rarity(line.split(":", 1)[1])
        else:
            title_lines.append(line)

    # If the warning split Item Class/Rarity from the item's Name/Base section, pull title from Section 1
    if not title_lines and len(sections) > 1 and len(sections[1]) <= 2:
        if not any(":" in ln for ln in sections[1]):
            title_lines = sections[1]
            body_start_idx = 2

    if not item_class:
        return None

    if len(title_lines) >= 2:
        name = title_lines[0]
        base_type = title_lines[1]
    elif len(title_lines) == 1:
        name = title_lines[0]
        base_type = title_lines[0]
    else:
        name = item_class
        base_type = item_class

    item_level = 0
    quality = 0
    sockets = 0
    corrupted = False
    unidentified = False
    mirrored = False

    weapon = WeaponStats()
    has_weapon_stats = False
    generic_ele_avg = 0.0

    defenses = DefenseStats()
    has_defense_stats = False

    requirements = ItemRequirements()
    mod_sections: list[list[str]] = []

    # --- Remaining Sections ---
    for sec in sections[body_start_idx:]:
        # Check single-line flags
        if len(sec) == 1 and sec[0].lower() in _FLAG_LINES:
            flag = sec[0].lower()
            if flag == "corrupted":
                corrupted = True
            elif flag == "unidentified":
                unidentified = True
            elif flag == "mirrored":
                mirrored = True
            continue

        # Check Requirements section
        if sec[0].startswith("Requirements:"):
            for line in sec[1:]:
                if line.startswith("Level:"):
                    requirements.level = _extract_first_int(line)
                elif line.startswith("Str:") or line.startswith("Strength:"):
                    requirements.str_req = _extract_first_int(line)
                elif line.startswith("Dex:") or line.startswith("Dexterity:"):
                    requirements.dex_req = _extract_first_int(line)
                elif line.startswith("Int:") or line.startswith("Intelligence:"):
                    requirements.int_req = _extract_first_int(line)
            continue

        # Check Item Level section
        if len(sec) == 1 and sec[0].startswith("Item Level:"):
            m = _RE_ILVL.match(sec[0])
            if m:
                item_level = int(m.group(1))
            continue

        # Check Sockets section
        if len(sec) == 1 and sec[0].startswith("Sockets:"):
            m = _RE_SOCKETS.match(sec[0])
            if m:
                tokens = re.findall(r"[SRGBW]", m.group(1).upper())
                sockets = len(tokens)
            continue

        # Check Stats / Properties section (Quality, Weapon Damage, Defenses)
        is_stats_section = False
        for line in sec:
            if (
                line.startswith("Quality:")
                or line.startswith("Physical Damage:")
                or line.startswith("Elemental Damage:")
                or line.startswith("Fire Damage:")
                or line.startswith("Cold Damage:")
                or line.startswith("Lightning Damage:")
                or line.startswith("Chaos Damage:")
                or line.startswith("Critical Hit Chance:")
                or line.startswith("Critical Strike Chance:")
                or line.startswith("Attacks per Second:")
                or line.startswith("Weapon Range:")
                or line.startswith("Armour:")
                or line.startswith("Evasion Rating:")
                or line.startswith("Energy Shield:")
                or line.startswith("Block chance:")
                or line.startswith("Chance to Block:")
                or line.startswith("Spirit:")
                or line.startswith("Reload Time:")
                or line.startswith("Sockets:")
            ):
                is_stats_section = True
                break

        if is_stats_section:
            for raw_line in sec:
                line = sanitize_poe2_line(raw_line)
                if line.startswith("Quality:"):
                    m = _RE_QUALITY.match(line)
                    if m:
                        quality = int(m.group(1))
                elif line.startswith("Sockets:"):
                    m = _RE_SOCKETS.match(line)
                    if m:
                        tokens = re.findall(r"[SRGBW]", m.group(1).upper())
                        sockets = len(tokens)
                elif line.startswith("Physical Damage:"):
                    weapon.physical = _extract_first_range(line)
                    has_weapon_stats = True
                elif line.startswith("Fire Damage:"):
                    weapon.fire = _extract_first_range(line)
                    has_weapon_stats = True
                elif line.startswith("Cold Damage:"):
                    weapon.cold = _extract_first_range(line)
                    has_weapon_stats = True
                elif line.startswith("Lightning Damage:"):
                    weapon.lightning = _extract_first_range(line)
                    has_weapon_stats = True
                elif line.startswith("Chaos Damage:"):
                    weapon.chaos = _extract_first_range(line)
                    has_weapon_stats = True
                elif line.startswith("Elemental Damage:"):
                    has_weapon_stats = True
                    # Support comma-separated ranges e.g. "12-40 (augmented), 5-90 (augmented)"
                    for lo, hi in _RE_DMG_RANGE.findall(line):
                        generic_ele_avg += (float(lo) + float(hi)) / 2.0
                elif line.startswith("Attacks per Second:"):
                    weapon.attacks_per_second = _extract_first_float(line)
                    has_weapon_stats = True
                elif line.startswith("Critical Hit Chance:") or line.startswith(
                    "Critical Strike Chance:"
                ):
                    weapon.critical_hit_chance = _extract_first_float(line)
                    has_weapon_stats = True
                elif line.startswith("Weapon Range:"):
                    weapon.weapon_range = _extract_first_float(line)
                    has_weapon_stats = True
                elif line.startswith("Armour:"):
                    defenses.armour = _extract_first_int(line)
                    has_defense_stats = True
                elif line.startswith("Evasion Rating:"):
                    defenses.evasion = _extract_first_int(line)
                    has_defense_stats = True
                elif line.startswith("Energy Shield:"):
                    defenses.energy_shield = _extract_first_int(line)
                    has_defense_stats = True
                elif line.startswith("Block chance:") or line.startswith("Chance to Block:"):
                    defenses.block_chance = _extract_first_int(line)
                    has_defense_stats = True
                elif line.startswith("Spirit:"):
                    defenses.spirit = _extract_first_int(line)
                    has_defense_stats = True
            continue

        # Skip instructional notes
        if all(line.startswith(_NOTE_PREFIXES) for line in sec):
            continue

        # Parse inline "Requires: Level 33, 39 Str, 29 Dex" or "Requires Level ..."
        if len(sec) == 1 and (sec[0].startswith("Requires ") or sec[0].startswith("Requires:")):
            if m_lvl := re.search(r"Level\s+(\d+)", sec[0], re.IGNORECASE):
                requirements.level = int(m_lvl.group(1))
            if m_str := re.search(r"(\d+)\s+Str", sec[0], re.IGNORECASE):
                requirements.str_req = int(m_str.group(1))
            if m_dex := re.search(r"(\d+)\s+Dex", sec[0], re.IGNORECASE):
                requirements.dex_req = int(m_dex.group(1))
            if m_int := re.search(r"(\d+)\s+Int", sec[0], re.IGNORECASE):
                requirements.int_req = int(m_int.group(1))
            continue

        # Otherwise, treat as candidate mod section (or Unique flavor text)
        mod_sections.append(sec)

    # Filter out Unique flavor text if it's the final candidate section
    if rarity == ItemRarity.UNIQUE and len(mod_sections) >= 2:
        if _looks_like_flavor_text(mod_sections[-1]):
            mod_sections.pop()

    mods: list[ItemMod] = []
    for sec in mod_sections:
        pending_tier: Optional[int] = None
        pending_kind: Optional[str] = None
        pending_type: ModType = ModType.EXPLICIT
        for line in sec:
            low = line.lower()
            if low in _FLAG_LINES:
                if low == "corrupted":
                    corrupted = True
                elif low == "unidentified":
                    unidentified = True
                elif low == "mirrored":
                    mirrored = True
                continue
            if line.startswith("Requires:") or line.startswith("Requires "):
                if m_lvl := re.search(r"Level\s+(\d+)", line, re.IGNORECASE):
                    requirements.level = int(m_lvl.group(1))
                if m_str := re.search(r"(\d+)\s+Str", line, re.IGNORECASE):
                    requirements.str_req = int(m_str.group(1))
                if m_dex := re.search(r"(\d+)\s+Dex", line, re.IGNORECASE):
                    requirements.dex_req = int(m_dex.group(1))
                if m_int := re.search(r"(\d+)\s+Int", line, re.IGNORECASE):
                    requirements.int_req = int(m_int.group(1))
                continue
            if m_adv := _RE_ADV_MOD_HEADER.match(line):
                hdr_kind = m_adv.group(1).lower()
                if hdr_kind == "prefix":
                    pending_kind = "P"
                    pending_type = ModType.EXPLICIT
                elif hdr_kind == "suffix":
                    pending_kind = "S"
                    pending_type = ModType.EXPLICIT
                elif hdr_kind == "implicit":
                    pending_kind = None
                    pending_type = ModType.IMPLICIT
                elif hdr_kind == "unique":
                    pending_kind = None
                    pending_type = ModType.UNIQUE
                elif hdr_kind == "rune":
                    pending_kind = None
                    pending_type = ModType.RUNE
                elif hdr_kind == "enchant":
                    pending_kind = None
                    pending_type = ModType.ENCHANT
                elif hdr_kind == "crafted":
                    pending_kind = None
                    pending_type = ModType.CRAFTED
                elif hdr_kind == "fractured":
                    pending_kind = None
                    pending_type = ModType.FRACTURED
                elif hdr_kind == "desecrated":
                    pending_kind = None
                    pending_type = ModType.DESECRATED
                m_tier = re.search(r"\(Tier:\s*(\d+)\)", line, re.IGNORECASE)
                pending_tier = int(m_tier.group(1)) if m_tier else None
                continue
            mods.append(
                _parse_mod_line(
                    line,
                    tier=pending_tier,
                    affix_kind=pending_kind,
                    default_mod_type=pending_type,
                )
            )

    final_weapon: Optional[WeaponStats] = None
    if has_weapon_stats:
        final_weapon = compute_weapon_dps(weapon, generic_ele_avg=generic_ele_avg)

    final_defenses: Optional[DefenseStats] = defenses if has_defense_stats else None
    is_bejewelled = any(
        re.search(r"\bbejewelled\b", m.text, re.IGNORECASE) for m in mods
    ) or bool(re.search(r"(?m)^\s*Bejewelled(?:\s*\(implicit\))?\s*$", normalized, re.IGNORECASE))

    return ParsedItem(
        raw_text=normalized,
        item_hash=compute_item_hash(normalized),
        item_class=item_class,
        rarity=rarity,
        name=name,
        base_type=base_type,
        item_level=item_level,
        quality=quality,
        sockets=sockets,
        weapon=final_weapon,
        defenses=final_defenses,
        requirements=requirements,
        mods=mods,
        corrupted=corrupted,
        unidentified=unidentified,
        mirrored=mirrored,
        is_bejewelled=is_bejewelled,
    )
