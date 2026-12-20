"""Path of Building 2 (PoB2) export code & pobb.in importer."""

from __future__ import annotations

import base64
import hashlib
import re
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field
from typing import Optional

import httpx

from poe2_overlay.core.dps_calc import compute_weapon_dps
from poe2_overlay.core.item_parser import compute_item_hash, parse_poe2_item
from poe2_overlay.core.models import (
    CharacterSummary,
    DamageRange,
    ItemMod,
    ItemRarity,
    ItemRequirements,
    ModType,
    ParsedItem,
    PassiveTreeSummary,
    WeaponStats,
)

# Case-insensitive PoB / poe.ninja slot name mapping
_PRIMARY_SLOT_MAP: dict[str, str] = {
    "weapon 1": "Weapon 1",
    "weapon 1 set 1": "Weapon 1",
    "weapon 1 (set 1)": "Weapon 1",
    "main hand": "Weapon 1",
    "weapon": "Weapon 1",
    "weapon 2": "Weapon 2",
    "weapon 2 set 1": "Weapon 2",
    "weapon 2 (set 1)": "Weapon 2",
    "off hand": "Weapon 2",
    "shield": "Weapon 2",
    "helmet": "Helmet",
    "body armour": "Body Armour",
    "gloves": "Gloves",
    "boots": "Boots",
    "amulet": "Amulet",
    "ring 1": "Ring 1",
    "ring 2": "Ring 2",
    "belt": "Belt",
    "flask 1": "Life Flask",
    "flask 2": "Mana Flask",
    "life flask": "Life Flask",
    "mana flask": "Mana Flask",
    "charm 1": "Charm 1",
    "charm 2": "Charm 2",
    "charm 3": "Charm 3",
}

_SWAP_SLOT_MAP: dict[str, str] = {
    "weapon 1 swap": "Weapon 1",
    "weapon 1 set 2": "Weapon 1",
    "weapon 1 (set 2)": "Weapon 1",
    "weapon 2 swap": "Weapon 2",
    "weapon 2 set 2": "Weapon 2",
    "weapon 2 (set 2)": "Weapon 2",
}

SLOT_DEFAULT_CLASS: dict[str, str] = {
    "Weapon 1": "Two Hand Swords",
    "Weapon 2": "Shields",
    "Helmet": "Helmets",
    "Body Armour": "Body Armours",
    "Gloves": "Gloves",
    "Boots": "Boots",
    "Amulet": "Amulets",
    "Ring 1": "Rings",
    "Ring 2": "Rings",
    "Belt": "Belts",
    "Life Flask": "Life Flasks",
    "Mana Flask": "Mana Flasks",
    "Charm 1": "Charms",
    "Charm 2": "Charms",
    "Charm 3": "Charms",
}

_RE_DMG_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")
_RE_FLOAT = re.compile(r"(\d+(?:\.\d+)?)")


@dataclass
class BuildImportResult:
    character: CharacterSummary
    equipped_items: dict[str, ParsedItem] = field(default_factory=dict)
    sheet_res: dict[str, int] = field(default_factory=dict)
    sheet_attrs: dict[str, int] = field(default_factory=dict)
    attr_reqs: dict[str, int] = field(default_factory=dict)


def decode_pob_code(code: str) -> str:
    """Decode a Base64url + zlib compressed Path of Building export string into XML."""
    cleaned = re.sub(r"\s+", "", code.strip())
    if not cleaned:
        raise ValueError("Empty Path of Building code.")

    pad = (-len(cleaned)) % 4
    cleaned += "=" * pad

    try:
        raw_bytes = base64.urlsafe_b64decode(cleaned)
        xml_bytes = zlib.decompress(raw_bytes)
        return xml_bytes.decode("utf-8", errors="replace")
    except Exception as exc:
        raise ValueError(f"Invalid Path of Building code: {exc}") from exc


def _infer_weapon_class(base_type: str, fallback: str) -> str:
    b = base_type.lower()
    if any(k in b for k in ("greatsword", "longsword", "broadsword", "flamberge", "bastard", "zweihander")):
        return "Two Hand Swords"
    if any(k in b for k in ("greathammer", "maul", "greatmace", "warhammer", "sledgehammer")):
        return "Two Hand Maces"
    if any(k in b for k in ("greataxe", "halberd", "poleaxe", "labrys")):
        return "Two Hand Axes"
    if "quarterstaff" in b:
        return "Quarterstaves"
    if "crossbow" in b:
        return "Crossbows"
    if "bow" in b:
        return "Bows"
    if "staff" in b:
        return "Staves"
    if "wand" in b:
        return "Wands"
    if "sceptre" in b:
        return "Sceptres"
    if "spear" in b:
        return "Spears"
    if "sword" in b:
        return "One Hand Swords"
    if "mace" in b or "club" in b or "hammer" in b:
        return "One Hand Maces"
    return fallback


def _parse_pob_item_block(raw_block: str, canonical_slot: str) -> Optional[ParsedItem]:
    """Parse either standard PoE2 clipboard text or PoB internal item text into a ParsedItem."""
    text = raw_block.strip()
    if not text:
        return None

    if text.startswith("Item Class:"):
        return parse_poe2_item(text)

    lines = [ln.strip() for ln in text.replace("\r\n", "\n").split("\n") if ln.strip()]
    if not lines:
        return None

    rarity = ItemRarity.RARE
    idx = 0
    if lines[0].lower().startswith("rarity:"):
        val = lines[0].split(":", 1)[1].strip().lower()
        for r in ItemRarity:
            if r.value.lower() == val:
                rarity = r
                break
        idx = 1

    name = lines[idx] if idx < len(lines) else canonical_slot
    base_type = name
    idx += 1
    if (
        idx < len(lines)
        and rarity in (ItemRarity.RARE, ItemRarity.UNIQUE)
        and ":" not in lines[idx]
    ):
        base_type = lines[idx]
        idx += 1

    item_level = 0
    quality = 0
    sockets = 0
    corrupted = False
    implicit_count = 0
    in_mods = False
    mods: list[ItemMod] = []
    reqs = ItemRequirements()

    weapon = WeaponStats()
    has_weapon_stats = False
    generic_ele_avg = 0.0

    skip_prefixes = (
        "Unique ID:",
        "Selected Variant:",
        "Variant:",
        "Has Alt Variant:",
        "Crafted:",
        "Prefix:",
        "Suffix:",
        "ArmourBasePercentile:",
        "EvasionBasePercentile:",
        "EnergyShieldBasePercentile:",
        "Catalyst:",
        "CatalystQuality:",
        "Radius:",
        "Limited to:",
        "Rune:",
    )

    for line in lines[idx:]:
        if line.startswith(skip_prefixes):
            continue
        if line.startswith("Item Level:"):
            m = re.search(r"(\d+)", line)
            if m:
                item_level = int(m.group(1))
            continue
        if line.startswith("Quality:"):
            m = re.search(r"(\d+)", line)
            if m:
                quality = int(m.group(1))
            continue
        if line.startswith("Sockets:"):
            sockets = len(re.findall(r"[SRGBW]", line.split(":", 1)[1].upper()))
            continue
        if line.startswith("LevelReq:"):
            m = re.search(r"(\d+)", line)
            if m:
                reqs.level = int(m.group(1))
            continue
        if line.startswith("Physical Damage:"):
            if m := _RE_DMG_RANGE.search(line):
                weapon.physical = DamageRange(min_dmg=float(m.group(1)), max_dmg=float(m.group(2)))
                has_weapon_stats = True
            continue
        if line.startswith("Lightning Damage:"):
            if m := _RE_DMG_RANGE.search(line):
                weapon.lightning = DamageRange(min_dmg=float(m.group(1)), max_dmg=float(m.group(2)))
                has_weapon_stats = True
            continue
        if line.startswith("Fire Damage:"):
            if m := _RE_DMG_RANGE.search(line):
                weapon.fire = DamageRange(min_dmg=float(m.group(1)), max_dmg=float(m.group(2)))
                has_weapon_stats = True
            continue
        if line.startswith("Cold Damage:"):
            if m := _RE_DMG_RANGE.search(line):
                weapon.cold = DamageRange(min_dmg=float(m.group(1)), max_dmg=float(m.group(2)))
                has_weapon_stats = True
            continue
        if line.startswith("Elemental Damage:"):
            has_weapon_stats = True
            for lo, hi in _RE_DMG_RANGE.findall(line):
                generic_ele_avg += (float(lo) + float(hi)) / 2.0
            continue
        if line.startswith("Attacks per Second:"):
            if m := _RE_FLOAT.search(line):
                weapon.attacks_per_second = float(m.group(1))
                has_weapon_stats = True
            continue
        if line.startswith("Critical Hit Chance:") or line.startswith("Critical Strike Chance:"):
            if m := _RE_FLOAT.search(line):
                weapon.critical_hit_chance = float(m.group(1))
                has_weapon_stats = True
            continue
        if line.startswith("Implicits:"):
            m = re.search(r"(\d+)", line)
            if m:
                implicit_count = int(m.group(1))
            in_mods = True
            continue
        if line.lower() == "corrupted":
            corrupted = True
            continue

        if in_mods:
            mod_type = ModType.IMPLICIT if implicit_count > 0 else ModType.EXPLICIT
            if "{rune}" in line.lower():
                mod_type = ModType.RUNE
            elif "{crafted}" in line.lower():
                mod_type = ModType.CRAFTED
            elif "{fractured}" in line.lower():
                mod_type = ModType.FRACTURED

            clean_mod = re.sub(r"\{[^}]+\}", "", line).strip()
            if clean_mod:
                mods.append(ItemMod(text=clean_mod, mod_type=mod_type))
                if implicit_count > 0:
                    implicit_count -= 1

    item_class = SLOT_DEFAULT_CLASS.get(canonical_slot, canonical_slot)
    if canonical_slot == "Weapon 1":
        item_class = _infer_weapon_class(base_type, item_class)

    final_weapon = (
        compute_weapon_dps(weapon, generic_ele_avg=generic_ele_avg)
        if has_weapon_stats
        else None
    )

    return ParsedItem(
        raw_text=text,
        item_hash=compute_item_hash(text),
        item_class=item_class,
        rarity=rarity,
        name=name,
        base_type=base_type,
        item_level=item_level,
        quality=quality,
        sockets=sockets,
        weapon=final_weapon,
        requirements=reqs,
        mods=mods,
        corrupted=corrupted,
    )


_IGNORED_SKILL_IDS = {
    "thornsplayer",
    "thorns player",
    "defaultattack",
    "default attack",
    "melee",
    "move",
}

_KNOWN_SUPPORT_NAMES = frozenset(
    {
        "lightning attunement",
        "living lightning",
        "cooldown recovery",
        "prolonged duration",
        "encroaching ground",
        "ancestral call",
        "lunar bombardment",
        "charge profusion",
        "refraction",
        "defensive stance",
        "rapid attacks",
        "martial tempo",
        "primal armament",
        "elemental focus",
        "concentrated effect",
        "close combat",
        "heft",
        "brutality",
        "culling strike",
        "execute",
        "overpower",
        "mobility",
        "inspiration",
        "persistence",
        "arcane tempo",
        "scattershot",
        "multishot",
        "fork",
        "chain",
        "pierce",
    }
)

_ROMAN_SUFFIX_RE = re.compile(r"\s+(?:i|ii|iii|iv|v)$", re.IGNORECASE)


def is_support_gem(
    *,
    name_spec: str = "",
    skill_id: str = "",
    gem_id: str = "",
    support_flag: str | bool = "",
) -> bool:
    """Return True if a PoB2 skill/gem entry is a Support Gem (never an Active/Persistent skill)."""
    if isinstance(support_flag, bool):
        if support_flag:
            return True
    elif str(support_flag).strip().lower() in ("true", "1", "yes"):
        return True

    for raw_id in (skill_id, gem_id):
        if not raw_id:
            continue
        tail = raw_id.rsplit("/", 1)[-1].lower()
        if tail.startswith("support") or "supportgem" in raw_id.lower() or "support" in tail:
            return True

    if name_spec:
        base_name = _ROMAN_SUFFIX_RE.sub("", name_spec.strip().lower()).strip()
        if base_name in _KNOWN_SUPPORT_NAMES:
            return True
        if name_spec.strip().lower().endswith(" support"):
            return True
    return False

def _clean_skill_id(skill_id: str) -> str:
    """Turn an internal PoE2 skillId/gemId like 'Metadata/Items/Gems/SkillGemTempestFlurry' into readable text."""
    tail = skill_id.rsplit("/", 1)[-1]
    for prefix in ("SkillGem", "SupportGem", "Player", "Unique"):
        if tail.startswith(prefix) and len(tail) > len(prefix):
            tail = tail[len(prefix):]
    # Split CamelCase into words
    words = re.sub(r"(?<!^)(?=[A-Z])", " ", tail).strip()
    return words or skill_id


def _extract_passive_tree(root: ET.Element) -> PassiveTreeSummary:
    tree_el = root.find("Tree")
    if tree_el is None:
        return PassiveTreeSummary()

    active_spec_idx = 0
    try:
        active_spec_idx = max(0, int(tree_el.attrib.get("activeSpec", "1")) - 1)
    except ValueError:
        active_spec_idx = 0

    specs = tree_el.findall("Spec")
    if not specs:
        return PassiveTreeSummary()

    spec = specs[active_spec_idx] if active_spec_idx < len(specs) else specs[0]
    nodes_raw = spec.attrib.get("nodes", "")
    node_ids: list[int] = []
    for tok in nodes_raw.split(","):
        tok = tok.strip()
        if tok.isdigit():
            node_ids.append(int(tok))

    tree_version = spec.attrib.get("treeVersion", "")
    sorted_str = ",".join(str(n) for n in sorted(node_ids))
    tree_hash = hashlib.sha256(sorted_str.encode("utf-8")).hexdigest()[:8] if node_ids else ""

    return PassiveTreeSummary(
        node_ids=node_ids,
        node_count=len(node_ids),
        tree_version=tree_version,
        tree_hash=tree_hash,
    )


def parse_pob_xml(xml_text: str, source_ref: str = "") -> BuildImportResult:
    """Parse Path of Building 2 XML into a BuildImportResult."""
    root = ET.fromstring(xml_text)

    build_el = root.find("Build")
    char_class = "Duelist"
    ascendancy = ""
    level = 1
    sheet_res: dict[str, int] = {}
    sheet_attrs: dict[str, int] = {}
    attr_reqs: dict[str, int] = {}

    if build_el is not None:
        char_class = build_el.attrib.get("className", char_class) or char_class
        ascendancy = build_el.attrib.get("ascendClassName", "")
        if ascendancy.lower() == "none":
            ascendancy = ""
        try:
            level = int(build_el.attrib.get("level", "1"))
        except ValueError:
            level = 1

        stat_map = {}
        for ps in build_el.findall("PlayerStat"):
            stat_name = ps.attrib.get("stat", "")
            val_str = ps.attrib.get("value", "")
            try:
                stat_map[stat_name] = int(round(float(val_str)))
            except ValueError:
                pass

        for pob_key, res_key in (
            ("FireResist", "fire"),
            ("ColdResist", "cold"),
            ("LightningResist", "lightning"),
            ("ChaosResist", "chaos"),
        ):
            if pob_key in stat_map:
                sheet_res[res_key] = stat_map[pob_key]

        for pob_key, attr_key in (("Str", "str"), ("Dex", "dex"), ("Int", "int")):
            if pob_key in stat_map:
                sheet_attrs[attr_key] = stat_map[pob_key]

        for pob_key, attr_key in (("ReqStr", "str"), ("ReqDex", "dex"), ("ReqInt", "int")):
            if pob_key in stat_map:
                attr_reqs[attr_key] = stat_map[pob_key]

    # Extract active / persistent / ascendancy skills ONLY (exclude Support Gems)
    skills: list[str] = []
    skills_el = root.find("Skills")
    if skills_el is not None:
        for gem in skills_el.iter("Gem"):
            if gem.attrib.get("enabled", "true").lower() == "false":
                continue
            skill_id = gem.attrib.get("skillId", "")
            gem_id = gem.attrib.get("gemId", "")
            name_spec = gem.attrib.get("nameSpec", "").strip()
            if is_support_gem(
                name_spec=name_spec,
                skill_id=skill_id,
                gem_id=gem_id,
                support_flag=gem.attrib.get("support", ""),
            ):
                continue
            if not name_spec:
                raw_id = skill_id or gem_id
                if raw_id:
                    name_spec = _clean_skill_id(raw_id)
            if name_spec:
                if name_spec.lower() in _IGNORED_SKILL_IDS:
                    continue
                if name_spec not in skills:
                    skills.append(name_spec)

    # Extract passive tree summary
    passive_tree = _extract_passive_tree(root)

    # Extract items & active item set slots (with swap & multi-set weapon fallback)
    equipped_items: dict[str, ParsedItem] = {}
    swap_candidates: dict[str, ParsedItem] = {}
    items_el = root.find("Items")
    if items_el is not None:
        items_by_id: dict[str, str] = {}
        for item_el in items_el.findall("Item"):
            item_id = item_el.attrib.get("id", "")
            if item_id and item_el.text:
                items_by_id[item_id] = item_el.text

        active_set_id = items_el.attrib.get("activeItemSet", "1")
        slot_elements = list(items_el.findall("Slot"))
        matched_set = None
        for item_set in items_el.findall("ItemSet"):
            if item_set.attrib.get("id") == active_set_id:
                matched_set = item_set
                break
        if matched_set is None:
            all_sets = items_el.findall("ItemSet")
            if all_sets:
                matched_set = all_sets[0]
        if matched_set is not None:
            slot_elements.extend(matched_set.findall("Slot"))

        used_item_ids: set[str] = set()
        for slot_el in slot_elements:
            raw_slot = slot_el.attrib.get("name", "").strip().lower()
            item_id = slot_el.attrib.get("itemId", "")
            if not raw_slot or not item_id or item_id == "0":
                continue
            if "abyssal" in raw_slot or "socket" in raw_slot:
                continue
            raw_block = items_by_id.get(item_id)
            if not raw_block:
                continue

            if raw_slot in _PRIMARY_SLOT_MAP:
                canonical = _PRIMARY_SLOT_MAP[raw_slot]
                parsed = _parse_pob_item_block(raw_block, canonical)
                if parsed is not None:
                    equipped_items[canonical] = parsed
                    used_item_ids.add(item_id)
            elif raw_slot in _SWAP_SLOT_MAP:
                canonical = _SWAP_SLOT_MAP[raw_slot]
                parsed = _parse_pob_item_block(raw_block, canonical)
                if parsed is not None:
                    swap_candidates[canonical] = parsed
                    used_item_ids.add(item_id)
            elif raw_slot.startswith(("weapon 1", "weapon1", "main hand")):
                parsed = _parse_pob_item_block(raw_block, "Weapon 1")
                if parsed is not None and "Weapon 1" not in equipped_items:
                    equipped_items["Weapon 1"] = parsed
                    used_item_ids.add(item_id)
            elif raw_slot.startswith(("weapon 2", "weapon2", "off hand")):
                parsed = _parse_pob_item_block(raw_block, "Weapon 2")
                if parsed is not None and "Weapon 2" not in equipped_items:
                    equipped_items["Weapon 2"] = parsed
                    used_item_ids.add(item_id)

        # If Weapon 1 / Weapon 2 wasn't filled in primary set, fall back to Swap set
        for w_slot in ("Weapon 1", "Weapon 2"):
            if w_slot not in equipped_items and w_slot in swap_candidates:
                equipped_items[w_slot] = swap_candidates[w_slot]

        # Final fallback: if Weapon 1 is still empty, pick any unassigned non-flask/charm/jewel item
        if "Weapon 1" not in equipped_items:
            _non_weapon_hints = ("flask", "charm", "jewel", "ring", "amulet", "belt", "greaves", "boots", "gloves", "wraps", "gauntlets", "plate", "vest", "armour", "robe", "mask", "helmet", "helm", "hood", "cap", "circlet", "crown")
            for item_id, raw_block in items_by_id.items():
                if item_id in used_item_ids:
                    continue
                low = raw_block.lower()
                header_chunk = "\n".join(low.splitlines()[:5])
                if any(h in header_chunk for h in _non_weapon_hints):
                    continue
                cand = _parse_pob_item_block(raw_block, "Weapon 1")
                if cand is not None:
                    equipped_items["Weapon 1"] = cand
                    break

    display_name = ascendancy or char_class
    character = CharacterSummary(
        name=display_name,
        char_class=char_class,
        ascendancy=ascendancy,
        level=level,
        source="pob2",
        source_ref=source_ref,
        skills=skills[:24],
        passive_tree=passive_tree,
    )
    return BuildImportResult(
        character=character,
        equipped_items=equipped_items,
        sheet_res=sheet_res,
        sheet_attrs=sheet_attrs,
        attr_reqs=attr_reqs,
    )


def import_from_pob_input(raw_input: str, timeout: float = 10.0) -> BuildImportResult:
    """Import a build from either a raw PoB2 export string or a pobb.in URL."""
    text = raw_input.strip()
    if not text:
        raise ValueError("Please paste a Path of Building 2 code or pobb.in link.")

    source_ref = ""
    if text.startswith("http://") or text.startswith("https://"):
        source_ref = text
        raw_url = text.rstrip("/")
        if "pobb.in/" in raw_url and not raw_url.endswith("/raw"):
            raw_url += "/raw"
        resp = httpx.get(raw_url, timeout=timeout, follow_redirects=True)
        resp.raise_for_status()
        text = resp.text.strip()

    xml_text = decode_pob_code(text)
    return parse_pob_xml(xml_text, source_ref=source_ref)
