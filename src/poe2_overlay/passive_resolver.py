"""Passive Tree & Keystone Resolver: maps passive hashes & Base Jewels to active keystones and stat bonuses."""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

from poe2_overlay.config import BUNDLED_DATA_DIR, DATA_DIR

logger = logging.getLogger("poe2_overlay.passive_resolver")

KEYSTONES_PATH = DATA_DIR / "poe2_keystones.json"
OPTIONAL_TREE_PATH = DATA_DIR / "poe2_tree.json"
NOTABLES_PATH = DATA_DIR / "poe2_notables.json"

_RE_LIFE_FLAT = re.compile(r"\+(\d+)\s+to\s+maximum\s+Life", re.IGNORECASE)
_RE_LIFE_PCT = re.compile(r"(\d+)%\s+increased\s+maximum\s+Life", re.IGNORECASE)
_RE_FIRE_RES = re.compile(r"([+\-]?\d+)%\s+to\s+Fire\s+Resistance", re.IGNORECASE)
_RE_COLD_RES = re.compile(r"([+\-]?\d+)%\s+to\s+Cold\s+Resistance", re.IGNORECASE)
_RE_LIGHT_RES = re.compile(r"([+\-]?\d+)%\s+to\s+Lightning\s+Resistance", re.IGNORECASE)
_RE_CHAOS_RES = re.compile(r"([+\-]?\d+)%\s+to\s+Chaos\s+Resistance", re.IGNORECASE)
_RE_ALL_ELE_RES = re.compile(r"([+\-]?\d+)%\s+to\s+all\s+Elemental\s+Resistances", re.IGNORECASE)
_RE_STR = re.compile(r"\+(\d+)\s+to\s+Strength", re.IGNORECASE)
_RE_DEX = re.compile(r"\+(\d+)\s+to\s+Dexterity", re.IGNORECASE)
_RE_INT = re.compile(r"\+(\d+)\s+to\s+Intelligence", re.IGNORECASE)
_RE_ALL_ATTR = re.compile(r"\+(\d+)\s+to\s+all\s+Attributes", re.IGNORECASE)
_RE_ARMOUR_PCT = re.compile(r"(\d+)%\s+increased\s+Armour\b", re.IGNORECASE)
_RE_EVASION_PCT = re.compile(r"(\d+)%\s+increased\s+Evasion(?:\s+Rating)?\b", re.IGNORECASE)
_RE_ES_PCT = re.compile(r"(\d+)%\s+increased\s+(?:maximum\s+)?Energy\s+Shield\b", re.IGNORECASE)
_RE_AR_EV_PCT = re.compile(r"(\d+)%\s+increased\s+Armour\s+and\s+Evasion", re.IGNORECASE)
_RE_EV_ES_PCT = re.compile(r"(\d+)%\s+increased\s+Evasion\s+and\s+Energy\s+Shield", re.IGNORECASE)
_RE_AR_ES_PCT = re.compile(r"(\d+)%\s+increased\s+Armour\s+and\s+Energy\s+Shield", re.IGNORECASE)
_RE_GLOBAL_DEF_PCT = re.compile(r"(\d+)%\s+increased\s+Global\s+Defences", re.IGNORECASE)


class PassiveBonuses(BaseModel):
    max_life: int = 0
    life_pct: float = 0.0
    fire_res: int = 0
    cold_res: int = 0
    lightning_res: int = 0
    chaos_res: int = 0
    str_bonus: int = 0
    dex_bonus: int = 0
    int_bonus: int = 0
    armour_pct: float = 0.0
    evasion_pct: float = 0.0
    energy_shield_pct: float = 0.0


class ResolvedPassives(BaseModel):
    active_keystones: list[str] = Field(default_factory=list)
    bonuses: PassiveBonuses = Field(default_factory=PassiveBonuses)
    resolved_node_count: int = 0
    jewel_count: int = 0


def _accumulate_stat_line(bonuses: PassiveBonuses, line: str) -> None:
    txt = line.strip()
    if not txt:
        return
    if m := _RE_LIFE_FLAT.search(txt):
        bonuses.max_life += int(m.group(1))
    if m := _RE_LIFE_PCT.search(txt):
        bonuses.life_pct += float(m.group(1))
    if m := _RE_ALL_ELE_RES.search(txt):
        val = int(m.group(1))
        bonuses.fire_res += val
        bonuses.cold_res += val
        bonuses.lightning_res += val
    else:
        if m := _RE_FIRE_RES.search(txt):
            bonuses.fire_res += int(m.group(1))
        if m := _RE_COLD_RES.search(txt):
            bonuses.cold_res += int(m.group(1))
        if m := _RE_LIGHT_RES.search(txt):
            bonuses.lightning_res += int(m.group(1))
    if m := _RE_CHAOS_RES.search(txt):
        bonuses.chaos_res += int(m.group(1))
    if m := _RE_ALL_ATTR.search(txt):
        val = int(m.group(1))
        bonuses.str_bonus += val
        bonuses.dex_bonus += val
        bonuses.int_bonus += val
    else:
        if m := _RE_STR.search(txt):
            bonuses.str_bonus += int(m.group(1))
        if m := _RE_DEX.search(txt):
            bonuses.dex_bonus += int(m.group(1))
        if m := _RE_INT.search(txt):
            bonuses.int_bonus += int(m.group(1))

    if m := _RE_GLOBAL_DEF_PCT.search(txt):
        val_f = float(m.group(1))
        bonuses.armour_pct += val_f
        bonuses.evasion_pct += val_f
        bonuses.energy_shield_pct += val_f
    elif m := _RE_AR_EV_PCT.search(txt):
        val_f = float(m.group(1))
        bonuses.armour_pct += val_f
        bonuses.evasion_pct += val_f
    elif m := _RE_EV_ES_PCT.search(txt):
        val_f = float(m.group(1))
        bonuses.evasion_pct += val_f
        bonuses.energy_shield_pct += val_f
    elif m := _RE_AR_ES_PCT.search(txt):
        val_f = float(m.group(1))
        bonuses.armour_pct += val_f
        bonuses.energy_shield_pct += val_f
    else:
        if m := _RE_ARMOUR_PCT.search(txt):
            bonuses.armour_pct += float(m.group(1))
        if m := _RE_EVASION_PCT.search(txt):
            bonuses.evasion_pct += float(m.group(1))
        if m := _RE_ES_PCT.search(txt):
            bonuses.energy_shield_pct += float(m.group(1))


@lru_cache(maxsize=4)
def load_keystones_map(path: Path = KEYSTONES_PATH) -> dict[int, dict[str, str]]:
    """Load PoE 2 keystone hash -> {name, effect} map from data/poe2_keystones.json."""
    target = path
    if not target.exists():
        bundled = BUNDLED_DATA_DIR / "poe2_keystones.json"
        if bundled.exists():
            target = bundled
        else:
            return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        out: dict[int, dict[str, str]] = {}
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(v, dict) and str(k).isdigit():
                    out[int(k)] = {
                        "name": str(v.get("name", "")).strip(),
                        "effect": str(v.get("effect", "")).strip(),
                    }
        return out
    except Exception as exc:
        logger.warning("Failed to load keystones map %s: %s", target, exc)
        return {}


def _load_optional_node_stats(
    tree_path: Path = OPTIONAL_TREE_PATH,
    notables_path: Path = NOTABLES_PATH,
) -> dict[int, tuple[str, list[str], bool]]:
    """Load optional node_id -> (name, stats, is_keystone) lookup from poe2_tree.json or poe2_notables.json."""
    nodes: dict[int, tuple[str, list[str], bool]] = {}

    if tree_path.exists():
        try:
            raw = json.loads(tree_path.read_text(encoding="utf-8"))
            raw_nodes = raw.get("nodes") if isinstance(raw, dict) else None
            if isinstance(raw_nodes, dict):
                for nid_str, nd in raw_nodes.items():
                    if not isinstance(nd, dict) or not str(nid_str).isdigit():
                        continue
                    nid = int(nid_str)
                    name = str(nd.get("name", "")).strip()
                    stats = [str(s) for s in (nd.get("stats") or []) if str(s).strip()]
                    is_ks = bool(nd.get("isKeystone", False))
                    nodes[nid] = (name, stats, is_ks)
        except Exception as exc:
            logger.debug("Optional poe2_tree.json parse skipped: %s", exc)

    if notables_path.exists():
        try:
            raw = json.loads(notables_path.read_text(encoding="utf-8"))
            for nd in (raw.get("notables") or []) if isinstance(raw, dict) else []:
                if not isinstance(nd, dict):
                    continue
                nid = int(nd.get("id", 0) or 0)
                if nid > 0 and nid not in nodes:
                    name = str(nd.get("name", "")).strip()
                    stats = [str(s) for s in (nd.get("stats") or []) if str(s).strip()]
                    nodes[nid] = (name, stats, False)
        except Exception as exc:
            logger.debug("Optional poe2_notables.json parse skipped: %s", exc)

    return nodes


def resolve_passives(
    hashes: list[int],
    jewels: Optional[list[dict[str, Any]]] = None,
    *,
    keystones_path: Path = KEYSTONES_PATH,
    tree_path: Path = OPTIONAL_TREE_PATH,
    notables_path: Path = NOTABLES_PATH,
) -> ResolvedPassives:
    """Resolve passive node hashes and socketed Base Jewels into active keystones and aggregated bonuses."""
    ks_map = load_keystones_map(keystones_path)
    node_stats_map = _load_optional_node_stats(tree_path=tree_path, notables_path=notables_path)

    active_keystones: list[str] = []
    seen_ks: set[str] = set()
    bonuses = PassiveBonuses()
    resolved_count = 0

    for nid in hashes:
        if nid in ks_map:
            ks_name = ks_map[nid]["name"]
            if ks_name and ks_name not in seen_ks:
                seen_ks.add(ks_name)
                active_keystones.append(ks_name)
            resolved_count += 1

        if nid in node_stats_map:
            name, stats, is_ks = node_stats_map[nid]
            if is_ks and name and name not in seen_ks:
                seen_ks.add(name)
                active_keystones.append(name)
            for line in stats:
                _accumulate_stat_line(bonuses, line)
            if nid not in ks_map:
                resolved_count += 1

    jewel_count = 0
    for jewel in jewels or []:
        if not isinstance(jewel, dict):
            continue
        jewel_count += 1
        for mod_field in ("implicitMods", "explicitMods", "fracturedMods", "craftedMods"):
            for line in jewel.get(mod_field) or []:
                _accumulate_stat_line(bonuses, str(line))

    return ResolvedPassives(
        active_keystones=active_keystones,
        bonuses=bonuses,
        resolved_node_count=resolved_count,
        jewel_count=jewel_count,
    )
