"""50-character PoE 2 Vendor & Stash Regex Search Generator (0 tokens, inspired by Exile Advisor)."""

from __future__ import annotations

from typing import Literal, Optional

from poe2_overlay.core.models import BuildProfile, EquippedGearState

SEARCH_LIMIT = 50

VendorPreset = Literal["smart", "res", "weapon", "boots", "defence"]

PRESET_LABELS: list[tuple[VendorPreset, str]] = [
    ("smart", "Smart (Build & Gaps)"),
    ("res", "Resistances"),
    ("weapon", "Weapon"),
    ("boots", "Boots (Move Speed)"),
    ("defence", "Defence & Life"),
]

# Short unambiguous PoE 2 vendor search substrings (keeps regex compact within 50-char limit)
_SHORT_TOKENS: dict[str, str] = {
    "life": "m li",
    "fire": "fire r",
    "cold": "cold r",
    "lightning": "lightn.*r",
    "chaos": "chaos r",
    "all_res": "all el",
    "move_speed": "movem",
    "attack_speed": "at.*sp",
    "cast_speed": "cast sp",
    "phys": "phys.*da",
    "lightning_dmg": "lightn.*da",
    "spell": "spell da",
    "skill_lvl": "level of all",
    "armour": "armour",
    "evasion": "evasion",
    "es": "energy sh",
    "spirit": "spirit",
    "sockets": "sockets",
}

_WEAPON_CLASS_TOKEN: dict[str, str] = {
    "two hand swords": "two hand sw",
    "one hand swords": "one hand sw",
    "two hand maces": "two hand ma",
    "one hand maces": "one hand ma",
    "two hand axes": "two hand ax",
    "one hand axes": "one hand ax",
    "quarterstaves": "quarterst",
    "bows": "[^s]bow",
    "crossbows": "crossbow",
    "spears": "spear",
    "flails": "flail",
    "claws": "claw",
    "daggers": "dagger",
    "wands": "wand",
    "sceptres": "sceptre",
    "staves": "[^r]staff",
    "traps": "trap",
    "talismans": "talisman",
}


def _pack_regex(tokens: list[str], limit: int = SEARCH_LIMIT) -> str:
    """Pack unique tokens into a quoted PoE 2 regex string strictly <= limit characters."""
    dedup: list[str] = []
    seen: set[str] = set()
    for t in tokens:
        clean = t.strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            dedup.append(clean)

    chosen: list[str] = []
    for tok in dedup:
        candidate = '"' + "|".join(chosen + [tok]) + '"'
        if len(candidate) <= limit:
            chosen.append(tok)
        elif not chosen:
            # Edge case: single token longer than limit
            chosen.append(tok[: limit - 2])
            break
    return '"' + "|".join(chosen) + '"' if chosen else ""


def generate_vendor_search(
    profile: Optional[BuildProfile],
    gear: Optional[EquippedGearState] = None,
    preset: VendorPreset = "smart",
) -> str:
    """Generate a ready-to-paste <=50 char PoE 2 vendor/stash search regex for the current build."""
    tokens: list[str] = []

    res_gaps = profile.res_gaps if profile else {"fire": -30, "cold": -30, "lightning": -30}
    sorted_res = sorted(
        ("fire", "cold", "lightning"),
        key=lambda e: res_gaps.get(e, 0),
    )
    missing_res = [e for e in sorted_res if res_gaps.get(e, 0) < 0]

    w = profile.stat_weights if profile else {}
    w1_cls = ""
    if gear and "Weapon 1" in gear.slots:
        w1_cls = gear.slots["Weapon 1"].item.item_class.lower()
    elif profile and profile.weapon_constraints.allowed_classes:
        w1_cls = profile.weapon_constraints.allowed_classes[0].lower()

    if preset == "res":
        for e in (missing_res or sorted_res)[:3]:
            tokens.append(_SHORT_TOKENS[e])
        tokens.append(_SHORT_TOKENS["all_res"])
        if res_gaps.get("chaos", 0) < -40:
            tokens.append(_SHORT_TOKENS["chaos"])
        return _pack_regex(tokens)

    if preset == "boots":
        tokens.append(_SHORT_TOKENS["move_speed"])
        tokens.append(_SHORT_TOKENS["life"])
        for e in missing_res[:2]:
            tokens.append(_SHORT_TOKENS[e])
        return _pack_regex(tokens)

    if preset == "weapon":
        if w1_cls in _WEAPON_CLASS_TOKEN:
            tokens.append(_WEAPON_CLASS_TOKEN[w1_cls])
        if w.get("spell_damage", 0) >= 0.6:
            tokens.extend([_SHORT_TOKENS["skill_lvl"], _SHORT_TOKENS["spell"], _SHORT_TOKENS["cast_speed"]])
        else:
            tokens.append(_SHORT_TOKENS["phys"])
            if w.get("weapon_lightning_dps", 0) >= 0.7:
                tokens.append(_SHORT_TOKENS["lightning_dmg"])
            tokens.append(_SHORT_TOKENS["attack_speed"])
        return _pack_regex(tokens)

    if preset == "defence":
        tokens.append(_SHORT_TOKENS["life"])
        if w.get("energy_shield", 0) >= 0.6:
            tokens.append(_SHORT_TOKENS["es"])
        elif w.get("armour", 0) >= w.get("evasion", 0):
            tokens.append(_SHORT_TOKENS["armour"])
        else:
            tokens.append(_SHORT_TOKENS["evasion"])
        for e in missing_res[:2]:
            tokens.append(_SHORT_TOKENS[e])
        return _pack_regex(tokens)

    # Default: "smart" — worst missing res + Life + Movement Speed / core offensive stat
    tokens.append(_SHORT_TOKENS["life"])
    for e in missing_res[:2]:
        tokens.append(_SHORT_TOKENS[e])
    tokens.append(_SHORT_TOKENS["move_speed"])
    if w.get("spell_damage", 0) >= 0.6:
        tokens.append(_SHORT_TOKENS["spell"])
    else:
        tokens.append(_SHORT_TOKENS["phys"])
        tokens.append(_SHORT_TOKENS["attack_speed"])
    return _pack_regex(tokens)
