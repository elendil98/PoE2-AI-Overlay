"""Passive Tree Diff Engine: compares current allocated nodes against a target build tree."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from poe2_overlay.config import BUNDLED_DATA_DIR, DATA_DIR

logger = logging.getLogger("poe2_overlay.tree_diff")

KEYSTONES_PATH = DATA_DIR / "poe2_keystones.json"
NOTABLES_PATH = DATA_DIR / "poe2_notables.json"
OPTIONAL_TREE_PATH = DATA_DIR / "poe2_tree.json"


class ResolvedNodeInfo(BaseModel):
    id: int
    name: str
    kind: Literal["keystone", "notable"]
    description: str = ""
    region: str = ""
    class_variants: dict[str, dict[str, object]] = Field(default_factory=dict)

    def for_class(self, char_class: str) -> ResolvedNodeInfo:
        """Return class-specific variant (e.g. Duelist: Ricochet -> Armed to the Teeth) if present."""
        if not char_class or not self.class_variants:
            return self
        cls_low = char_class.strip().lower()
        for k, v in self.class_variants.items():
            if k.strip().lower() == cls_low and isinstance(v, dict):
                v_name = str(v.get("name", "")).strip() or self.name
                raw_stats = v.get("stats")
                v_stats = (
                    [str(s).strip() for s in raw_stats if str(s).strip()]
                    if isinstance(raw_stats, list)
                    else []
                )
                return self.model_copy(
                    update={
                        "name": v_name,
                        "description": "; ".join(v_stats[:3]) or self.description,
                    }
                )
        return self


class TreeDiffToAdd(BaseModel):
    keystones: list[ResolvedNodeInfo] = Field(default_factory=list)
    notables: list[ResolvedNodeInfo] = Field(default_factory=list)
    minor_count: int = 0


class TreeDiffToRemove(BaseModel):
    extra_keystones: list[ResolvedNodeInfo] = Field(default_factory=list)
    extra_notables: list[ResolvedNodeInfo] = Field(default_factory=list)
    extra_minors: int = 0


class PassiveTreeDiff(BaseModel):
    matched_count: int = 0
    current_count: int = 0
    target_count: int = 0
    to_add: TreeDiffToAdd = Field(default_factory=TreeDiffToAdd)
    to_remove: TreeDiffToRemove = Field(default_factory=TreeDiffToRemove)


def _resolve_data_file(primary: Path, filename: str) -> Optional[Path]:
    if primary.exists():
        return primary
    bundled = BUNDLED_DATA_DIR / filename
    if bundled.exists():
        return bundled
    return None


@lru_cache(maxsize=4)
def load_tree_node_lookup(
    keystones_path: Path = KEYSTONES_PATH,
    notables_path: Path = NOTABLES_PATH,
    tree_path: Path = OPTIONAL_TREE_PATH,
) -> dict[int, ResolvedNodeInfo]:
    """Load node_id -> ResolvedNodeInfo from poe2_keystones.json, poe2_notables.json & optional poe2_tree.json."""
    lookup: dict[int, ResolvedNodeInfo] = {}

    ks_file = _resolve_data_file(keystones_path, "poe2_keystones.json")
    if ks_file is not None:
        try:
            raw = json.loads(ks_file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in raw.items():
                    if isinstance(v, dict) and str(k).isdigit():
                        nid = int(k)
                        lookup[nid] = ResolvedNodeInfo(
                            id=nid,
                            name=str(v.get("name", "")).strip(),
                            kind="keystone",
                            description=str(v.get("effect", "")).strip(),
                        )
        except Exception as exc:
            logger.warning("Failed to load keystones %s: %s", ks_file, exc)

    not_file = _resolve_data_file(notables_path, "poe2_notables.json")
    if not_file is not None:
        try:
            raw = json.loads(not_file.read_text(encoding="utf-8"))
            entries = raw.get("notables") if isinstance(raw, dict) else []
            for nd in entries or []:
                if not isinstance(nd, dict):
                    continue
                nid = int(nd.get("id", 0) or 0)
                if nid <= 0:
                    continue
                name = str(nd.get("name", "")).strip()
                if not name:
                    continue
                raw_kind = str(nd.get("kind", "notable")).strip().lower()
                kind: Literal["keystone", "notable"] = (
                    "keystone" if raw_kind == "keystone" else "notable"
                )
                stats = [str(s).strip() for s in (nd.get("stats") or []) if str(s).strip()]
                desc = "; ".join(stats[:3])
                region = str(nd.get("region", "")).strip()
                raw_variants = nd.get("class_variants")
                variants: dict[str, dict[str, object]] = (
                    raw_variants if isinstance(raw_variants, dict) else {}
                )
                if nid in lookup:
                    # Keep authoritative keystone effect, enrich region if missing
                    if not lookup[nid].region and region:
                        lookup[nid] = lookup[nid].model_copy(update={"region": region})
                    if not lookup[nid].description and desc:
                        lookup[nid] = lookup[nid].model_copy(update={"description": desc})
                    if variants and not lookup[nid].class_variants:
                        lookup[nid] = lookup[nid].model_copy(update={"class_variants": variants})
                else:
                    lookup[nid] = ResolvedNodeInfo(
                        id=nid,
                        name=name,
                        kind=kind,
                        description=desc,
                        region=region,
                        class_variants=variants,
                    )
        except Exception as exc:
            logger.warning("Failed to load notables %s: %s", not_file, exc)

    if tree_path.exists():
        try:
            raw = json.loads(tree_path.read_text(encoding="utf-8"))
            raw_nodes = raw.get("nodes") if isinstance(raw, dict) else None
            if isinstance(raw_nodes, dict):
                for nid_str, nd in raw_nodes.items():
                    if not isinstance(nd, dict) or not str(nid_str).isdigit():
                        continue
                    nid = int(nid_str)
                    if nid in lookup:
                        continue
                    is_ks = bool(nd.get("isKeystone", False))
                    is_not = bool(nd.get("isNotable", False))
                    if not is_ks and not is_not:
                        continue
                    name = str(nd.get("name", "")).strip()
                    if not name:
                        continue
                    stats = [str(s).strip() for s in (nd.get("stats") or []) if str(s).strip()]
                    lookup[nid] = ResolvedNodeInfo(
                        id=nid,
                        name=name,
                        kind="keystone" if is_ks else "notable",
                        description="; ".join(stats[:3]),
                    )
        except Exception as exc:
            logger.debug("Optional poe2_tree.json skipped: %s", exc)

    return lookup


def compute_tree_diff(
    current_node_ids: Iterable[int],
    target_node_ids: Iterable[int],
    tree_data: Optional[dict[int, ResolvedNodeInfo]] = None,
    char_class: str = "",
) -> PassiveTreeDiff:
    """Compare current allocated passive node IDs against target build node IDs.

    Returns resolved keystones/notables (adapted via `for_class(char_class)` for switchable nodes)
    and minor counts for both `to_add` and `to_remove`, plus `matched_count`.
    """
    lookup = tree_data if tree_data is not None else load_tree_node_lookup()
    cur_set = {int(n) for n in current_node_ids if int(n) > 0}
    tgt_set = {int(n) for n in target_node_ids if int(n) > 0}

    matched_count = len(cur_set & tgt_set)
    add_ids = tgt_set - cur_set
    remove_ids = cur_set - tgt_set

    add_ks: list[ResolvedNodeInfo] = []
    add_not: list[ResolvedNodeInfo] = []
    add_minors = 0
    for nid in add_ids:
        info = lookup.get(nid)
        if info is None:
            add_minors += 1
        else:
            resolved = info.for_class(char_class) if char_class else info
            if resolved.kind == "keystone":
                add_ks.append(resolved)
            else:
                add_not.append(resolved)

    rem_ks: list[ResolvedNodeInfo] = []
    rem_not: list[ResolvedNodeInfo] = []
    rem_minors = 0
    for nid in remove_ids:
        info = lookup.get(nid)
        if info is None:
            rem_minors += 1
        else:
            resolved = info.for_class(char_class) if char_class else info
            if resolved.kind == "keystone":
                rem_ks.append(resolved)
            else:
                rem_not.append(resolved)

    add_ks.sort(key=lambda n: n.name.lower())
    add_not.sort(key=lambda n: n.name.lower())
    rem_ks.sort(key=lambda n: n.name.lower())
    rem_not.sort(key=lambda n: n.name.lower())

    return PassiveTreeDiff(
        matched_count=matched_count,
        current_count=len(cur_set),
        target_count=len(tgt_set),
        to_add=TreeDiffToAdd(
            keystones=add_ks,
            notables=add_not,
            minor_count=add_minors,
        ),
        to_remove=TreeDiffToRemove(
            extra_keystones=rem_ks,
            extra_notables=rem_not,
            extra_minors=rem_minors,
        ),
    )


def diff_to_compact_dict(diff: PassiveTreeDiff, max_notables: int = 20) -> dict[str, object]:
    """Serialize a PassiveTreeDiff into AI-friendly JSON with names & descriptions (NO raw node IDs)."""
    def _fmt(nodes: list[ResolvedNodeInfo]) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for n in nodes[:max_notables]:
            entry: dict[str, str] = {"name": n.name}
            if n.description:
                entry["effect"] = n.description[:260]
            if n.region:
                entry["region"] = n.region
            out.append(entry)
        return out

    return {
        "matched_count": diff.matched_count,
        "current_count": diff.current_count,
        "target_count": diff.target_count,
        "to_add": {
            "keystones": _fmt(diff.to_add.keystones),
            "notables": _fmt(diff.to_add.notables),
            "minor_count": diff.to_add.minor_count,
        },
        "to_remove": {
            "extra_keystones": _fmt(diff.to_remove.extra_keystones),
            "extra_notables": _fmt(diff.to_remove.extra_notables),
            "extra_minors": diff.to_remove.extra_minors,
        },
    }
