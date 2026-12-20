"""Official Path of Building 2 Passive Tree DB downloader, parser, and local RAG filter."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Optional

import httpx
from pydantic import BaseModel, Field

from poe2_overlay.config import DATA_DIR
from poe2_overlay.core.io_utils import atomic_write_text, backup_corrupt_file
from poe2_overlay.core.models import BuildTraits

DEFAULT_TREE_DB_PATH = DATA_DIR / "poe2_notables.json"
GITHUB_TREEDATA_API = (
    "https://api.github.com/repos/PathOfBuildingCommunity/PathOfBuilding-PoE2/contents/src/TreeData"
)
RAW_TREE_URL_TMPL = (
    "https://raw.githubusercontent.com/PathOfBuildingCommunity/PathOfBuilding-PoE2/dev/src/TreeData/{version}/tree.lua"
)

_RE_VERSION_DIR = re.compile(r"^\d+_\d+$")
_RE_GROUP_BLOCK = re.compile(r"\t\t\[(\d+)\]=\{(.*?)\n\t\t\}", re.DOTALL)
_RE_XY = re.compile(r"\bx=(-?\d+(?:\.\d+)?).*?\by=(-?\d+(?:\.\d+)?)", re.DOTALL)
_RE_NODE_HEADER = re.compile(r"\n\t\t\[(\d+)\]=\{")
_RE_NAME = re.compile(r'\bname="((?:[^"\\]|\\.)*)"')
_RE_ASCEND = re.compile(r'\bascendancyName="((?:[^"\\]|\\.)*)"')
_RE_GROUP_ID = re.compile(r"\bgroup=(\d+)")
_RE_STAT_LINE = re.compile(r'\[\d+\]="((?:[^"\\]|\\.)*)"')


class PassiveNotable(BaseModel):
    id: int
    name: str
    kind: str = "notable"  # "notable" | "keystone"
    region: str = "Center"
    stats: list[str] = Field(default_factory=list)
    class_variants: dict[str, dict[str, object]] = Field(default_factory=dict)


class PassiveTreeDatabase(BaseModel):
    tree_version: str = ""
    notables: list[PassiveNotable] = Field(default_factory=list)


def _coords_to_region(x: float, y: float) -> str:
    """Convert PoE 2 passive tree (x, y) coordinates into an intuitive compass direction."""
    dist = math.hypot(x, y)
    if dist < 1200.0:
        return "Center"
    # In PoE tree coords, +y points South (down) and +x points East (right)
    angle_deg = math.degrees(math.atan2(y, x))
    if -22.5 <= angle_deg < 22.5:
        return "East (Ranger)"
    if 22.5 <= angle_deg < 67.5:
        return "South-East (Duelist/Huntress)"
    if 67.5 <= angle_deg < 112.5:
        return "South (Mercenary/Duelist)"
    if 112.5 <= angle_deg < 157.5:
        return "South-West (Warrior)"
    if angle_deg >= 157.5 or angle_deg < -157.5:
        return "West (Warrior/Druid)"
    if -157.5 <= angle_deg < -112.5:
        return "North-West (Druid/Templar)"
    if -112.5 <= angle_deg < -67.5:
        return "North (Witch/Sorceress)"
    return "North-East (Monk/Shadow)"


def _unescape_lua_str(s: str) -> str:
    return s.replace('\\"', '"').replace("\\n", " ").replace("\\\\", "\\").strip()


def parse_pob2_tree_lua(lua_text: str, tree_version: str = "") -> PassiveTreeDatabase:
    """Extract all non-ascendancy Notables and Keystones with real stats and regions from PoB2 tree.lua."""
    # 1. Extract groups coordinates (PoB2 tree.lua uses unquoted keys: \tgroups={ and \tnodes={)
    groups_pos = lua_text.find("\tgroups={")
    if groups_pos < 0:
        groups_pos = lua_text.find('["groups"]={')
    nodes_pos = lua_text.find("\tnodes={")
    if nodes_pos < 0:
        nodes_pos = lua_text.find('["nodes"]={')
    group_coords: dict[int, tuple[float, float]] = {}

    if groups_pos >= 0:
        # Find the next top-level key after groups={
        end_groups = lua_text.find("\n\t},", groups_pos)
        groups_slice = lua_text[groups_pos:end_groups] if end_groups > groups_pos else lua_text[groups_pos:]
        for m in _RE_GROUP_BLOCK.finditer(groups_slice):
            gid = int(m.group(1))
            xy = _RE_XY.search(m.group(2))
            if xy:
                group_coords[gid] = (float(xy.group(1)), float(xy.group(2)))

    # 2. Extract Notable & Keystone nodes from ["nodes"]={ ...
    if nodes_pos < 0:
        return PassiveTreeDatabase(tree_version=tree_version, notables=[])

    nodes_slice = lua_text[nodes_pos:]
    matches = list(_RE_NODE_HEADER.finditer(nodes_slice))
    notables: list[PassiveNotable] = []
    seen_ids: set[int] = set()

    for idx, m in enumerate(matches):
        node_id = int(m.group(1))
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(nodes_slice)
        block = nodes_slice[start:end]

        is_notable = "isNotable=true" in block
        is_keystone = "isKeystone=true" in block
        if not (is_notable or is_keystone):
            continue
        # Skip ascendancy nodes (we want main passive tree notables/keystones)
        if _RE_ASCEND.search(block):
            continue

        m_name = _RE_NAME.search(block)
        if not m_name:
            continue
        name = _unescape_lua_str(m_name.group(1))
        if not name or node_id in seen_ids:
            continue

        # Extract top-level stats={...} (NOT nested inside options={ Class={ stats={...} } }!)
        options_pos = block.find("\n\t\t\toptions={")
        top_block = block
        class_variants: dict[str, dict[str, object]] = {}
        if options_pos >= 0:
            # Find the closing "\n\t\t\t}," of the options block
            opts_end = block.find("\n\t\t\t},", options_pos)
            if opts_end > options_pos:
                opts_slice = block[options_pos:opts_end]
                top_block = block[:options_pos] + block[opts_end + len("\n\t\t\t},"):]
                for om in re.finditer(r"\t\t\t\t([A-Za-z]+)=\{(.*?)\n\t\t\t\t\}", opts_slice, re.DOTALL):
                    cls_name = om.group(1)
                    cls_body = om.group(2)
                    cm_name = _RE_NAME.search(cls_body)
                    c_stats: list[str] = []
                    c_st_pos = cls_body.find("stats={")
                    if c_st_pos >= 0:
                        c_st_end = cls_body.find("}", c_st_pos)
                        if c_st_end > c_st_pos:
                            for sm in _RE_STAT_LINE.finditer(cls_body[c_st_pos:c_st_end]):
                                cleaned = _unescape_lua_str(sm.group(1))
                                if cleaned:
                                    c_stats.append(cleaned)
                    if cm_name and c_stats:
                        class_variants[cls_name] = {
                            "name": _unescape_lua_str(cm_name.group(1)),
                            "stats": c_stats,
                        }

        stats: list[str] = []
        st_pos = top_block.find("stats={")
        if st_pos >= 0:
            st_end = top_block.find("}", st_pos)
            if st_end > st_pos:
                for sm in _RE_STAT_LINE.finditer(top_block[st_pos:st_end]):
                    cleaned = _unescape_lua_str(sm.group(1))
                    if cleaned:
                        stats.append(cleaned)

        if not stats:
            continue

        region = "Center"
        if m_gid := _RE_GROUP_ID.search(block):
            coords = group_coords.get(int(m_gid.group(1)))
            if coords:
                region = _coords_to_region(*coords)

        seen_ids.add(node_id)
        notables.append(
            PassiveNotable(
                id=node_id,
                name=name,
                kind="keystone" if is_keystone else "notable",
                region=region,
                stats=stats,
                class_variants=class_variants,
            )
        )

    return PassiveTreeDatabase(tree_version=tree_version, notables=notables)


def fetch_latest_tree_version(timeout: float = 10.0) -> str:
    """Query GitHub PathOfBuilding-PoE2 for the latest numeric TreeData version folder (e.g. '1_0')."""
    resp = httpx.get(
        GITHUB_TREEDATA_API,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "PoE2-AI-Advisor"},
        timeout=timeout,
    )
    resp.raise_for_status()
    versions = [
        item["name"]
        for item in resp.json()
        if isinstance(item, dict)
        and item.get("type") == "dir"
        and _RE_VERSION_DIR.match(item.get("name", ""))
    ]
    if not versions:
        return "1_0"
    versions.sort(key=lambda v: tuple(int(p) for p in v.split("_")))
    return versions[-1]


def sync_passive_tree_db(
    version: Optional[str] = None,
    db_path: Path = DEFAULT_TREE_DB_PATH,
    timeout: float = 25.0,
) -> PassiveTreeDatabase:
    """Download official PoB2 tree.lua from GitHub and save compact poe2_notables.json."""
    ver = version or fetch_latest_tree_version()
    url = RAW_TREE_URL_TMPL.format(version=ver)
    resp = httpx.get(url, headers={"User-Agent": "PoE2-AI-Advisor"}, timeout=timeout)
    resp.raise_for_status()

    db = parse_pob2_tree_lua(resp.text, tree_version=ver)
    atomic_write_text(db_path, db.model_dump_json(indent=2))
    return db


def load_passive_tree_db(db_path: Path = DEFAULT_TREE_DB_PATH) -> Optional[PassiveTreeDatabase]:
    if not db_path.exists():
        return None
    try:
        return PassiveTreeDatabase.model_validate_json(db_path.read_text(encoding="utf-8"))
    except Exception as exc:
        backup_corrupt_file(db_path, str(exc))
        return None


def find_relevant_notables(
    db: PassiveTreeDatabase,
    core_skills: list[str],
    traits: Optional[BuildTraits] = None,
    limit: int = 32,
) -> list[PassiveNotable]:
    """Fast 0-token local RAG filter selecting the most relevant verified PoE 2 notables."""
    positive_terms: list[tuple[str, float]] = []
    excluded_terms: list[str] = []

    if traits is not None:
        ws = traits.weapon_style.lower()
        if "two" in ws or "2h" in ws:
            positive_terms.extend([("two hand", 3.5), ("sword", 2.5), ("melee", 2.0), ("ready stance", 3.0)])
            excluded_terms.extend(["one handed", "with shields", "dual wield", "bow", "crossbow", "wand", "spell damage", "minion"])
        elif "one" in ws or "1h" in ws:
            positive_terms.extend([("one hand", 3.5), ("shield", 2.0), ("melee", 2.0)])
            excluded_terms.extend(["two hand", "bow", "crossbow", "wand", "minion"])
        elif "dual" in ws:
            positive_terms.extend([("dual wield", 3.5), ("one hand", 2.0), ("attack speed", 2.0)])
            excluded_terms.extend(["two hand", "shield", "bow", "wand", "minion"])
        elif "bow" in ws or "crossbow" in ws:
            positive_terms.extend([("bow", 3.0), ("crossbow", 3.0), ("projectile", 2.5)])
            excluded_terms.extend(["melee", "two hand", "minion", "spell damage"])
        elif "caster" in ws or "staff" in ws:
            positive_terms.extend([("spell", 3.0), ("cast speed", 2.5), ("elemental", 2.0)])
            excluded_terms.extend(["melee", "attack damage", "bow", "crossbow"])

        for d in traits.damage_types:
            positive_terms.append((d.lower(), 2.6))
        for a in traits.ailments:
            positive_terms.append((a.lower(), 2.8))
        for df in traits.defenses:
            positive_terms.append((df.lower(), 1.8))
        for ex in traits.excluded_traits:
            ex_low = ex.lower().strip()
            if ex_low:
                excluded_terms.append(ex_low)
                if ex_low == "bleed":
                    excluded_terms.append("bleeding")

    # Add skill-specific hints
    sk_joined = " ".join(core_skills).lower()
    if "slash" in sk_joined or "blade" in sk_joined:
        positive_terms.extend([("sword", 3.2), ("ready stance", 3.5), ("attack speed", 2.0)])
    if "thunder" in sk_joined or "lightning" in sk_joined or "charged" in sk_joined:
        positive_terms.extend([("lightning", 2.5), ("electrocute", 2.8), ("shock", 2.2)])

    if not positive_terms:
        positive_terms = [("attack", 2.0), ("damage", 1.5), ("armour", 1.5), ("evasion", 1.5)]

    scored: list[tuple[float, PassiveNotable]] = []
    for node in db.notables:
        blob = (node.name + " " + " ".join(node.stats)).lower()

        if any(ex in blob for ex in excluded_terms):
            continue

        score = 0.0
        for term, weight in positive_terms:
            if term in blob:
                score += weight
        if score > 0:
            scored.append((score, node))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [node for _, node in scored[:limit]]
