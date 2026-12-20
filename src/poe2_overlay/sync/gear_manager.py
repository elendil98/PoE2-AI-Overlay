"""Equipped gear persistence, live resistance/attribute recalculation, and build sync orchestration."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Optional

from poe2_overlay.config import DATA_DIR
from poe2_overlay.core.io_utils import atomic_write_text, backup_corrupt_file
from poe2_overlay.core.item_taxonomy import (
    CASTER_DISPLAY,
    ONE_HAND_DISPLAY,
    RANGED_DISPLAY,
    SHIELD_DISPLAY,
    TWO_HAND_DISPLAY,
)
from poe2_overlay.core.models import (
    CANONICAL_SLOTS,
    BuildBlueprint,
    BuildProfile,
    EquippedGearState,
    EquippedSlotItem,
    ItemRarity,
    ParsedItem,
)
from poe2_overlay.core.stat_extractor import (
    extract_item_stats,
    is_two_handed_weapon,
    map_item_class_to_slot,
)
from poe2_overlay.passive_resolver import resolve_passives
from poe2_overlay.stat_aggregator import compute_effective_stats
from poe2_overlay.sync.pob_importer import BuildImportResult
from poe2_overlay.sync.profile_builder import (
    build_heuristic_profile,
    synthesize_profile_with_gemini,
)

DEFAULT_GEAR_PATH = DATA_DIR / "equipped_gear.json"
DEFAULT_PROFILE_PATH = DATA_DIR / "build_profile.json"
PROFILES_DIR = DATA_DIR / "profiles"


def sanitize_profile_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_\- ]+", "", name.strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("_-")
    return cleaned[:40] or "default"


def _compute_slot_score(slot: str, eq: EquippedSlotItem) -> float:
    """Quick deterministic 0-100 quality score for ranking weakest equipped slots."""
    s = eq.stats
    item = eq.item
    if slot == "Weapon 1" and item.weapon and item.weapon.total_dps > 0:
        return round(min(100.0, item.weapon.total_dps / 6.0), 1)

    total_res = s.fire_res + s.cold_res + s.lightning_res + int(s.chaos_res * 1.4)
    total_attr = s.str_bonus + s.dex_bonus + s.int_bonus
    score = (
        s.max_life * 0.45
        + total_res * 0.55
        + total_attr * 0.35
        + s.movement_speed * 1.2
        + s.attack_speed_pct * 1.1
        + (item.item_level * 0.15)
    )
    # Equipped Uniques carry build-defining mechanics not captured by plain Life/Res sums
    if item.rarity == ItemRarity.UNIQUE:
        score = max(score, 42.0)
    return round(min(100.0, score), 1)


def _compute_profile_hash(profile: BuildProfile, gear: EquippedGearState) -> str:
    payload = {
        "char": profile.character.model_dump(),
        "weights": profile.stat_weights,
        "weapon_constraints": profile.weapon_constraints.model_dump(),
        "res_gaps": profile.res_gaps,
        "attr_totals": profile.attr_totals,
        "attr_margins": profile.attr_margins,
        "active_keystones": profile.active_keystones,
        "slots": {k: v.item.item_hash for k, v in sorted(gear.slots.items())},
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


class GearManager:
    """Manages multi-character equipped_gear.json and build_profile.json with instant local recalculation."""

    def __init__(
        self,
        gear_path: Optional[Path] = None,
        profile_path: Optional[Path] = None,
        profiles_dir: Path = PROFILES_DIR,
        active_profile: str = "default",
    ) -> None:
        self._explicit_paths = gear_path is not None or profile_path is not None
        self.profiles_dir = profiles_dir
        self.active_profile = sanitize_profile_name(active_profile)

        if self._explicit_paths:
            self.gear_path = gear_path or DEFAULT_GEAR_PATH
            self.profile_path = profile_path or DEFAULT_PROFILE_PATH
            self.blueprint_path = self.profile_path.parent / "build_blueprint.json"
        else:
            self._migrate_legacy_if_needed()
            self._bind_profile_paths(self.active_profile)

        self.gear = self._load_gear()
        self.profile = self._load_profile()
        self.blueprint = self._load_blueprint()

    def _migrate_legacy_if_needed(self) -> None:
        """One-time zero-loss migration from root data/*.json into data/profiles/default/."""
        if self.profiles_dir != PROFILES_DIR:
            return
        if self.profiles_dir.exists() and any(self.profiles_dir.iterdir()):
            return
        if DEFAULT_GEAR_PATH.exists() or DEFAULT_PROFILE_PATH.exists():
            target_dir = self.profiles_dir / "default"
            target_dir.mkdir(parents=True, exist_ok=True)
            if DEFAULT_GEAR_PATH.exists():
                shutil.copy2(DEFAULT_GEAR_PATH, target_dir / "equipped_gear.json")
            if DEFAULT_PROFILE_PATH.exists():
                shutil.copy2(DEFAULT_PROFILE_PATH, target_dir / "build_profile.json")

    def _bind_profile_paths(self, profile_name: str) -> None:
        slug = sanitize_profile_name(profile_name)
        self.active_profile = slug
        p_dir = self.profiles_dir / slug
        p_dir.mkdir(parents=True, exist_ok=True)
        self.gear_path = p_dir / "equipped_gear.json"
        self.profile_path = p_dir / "build_profile.json"
        self.blueprint_path = p_dir / "build_blueprint.json"

    def list_profiles(self) -> list[str]:
        if self._explicit_paths:
            return [self.active_profile]
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        names = sorted(p.name for p in self.profiles_dir.iterdir() if p.is_dir())
        if self.active_profile not in names:
            names.append(self.active_profile)
            names.sort()
        return names

    def switch_profile(self, profile_name: str) -> str:
        slug = sanitize_profile_name(profile_name)
        if not self._explicit_paths:
            self._bind_profile_paths(slug)
        self.gear = self._load_gear()
        self.profile = self._load_profile()
        self.blueprint = self._load_blueprint()
        return self.active_profile

    def create_profile(self, profile_name: str) -> str:
        slug = sanitize_profile_name(profile_name)
        if not self._explicit_paths:
            self._bind_profile_paths(slug)
        self.gear = EquippedGearState()
        self.profile = None
        self.blueprint = None
        self.save()
        return self.active_profile

    def rename_profile(self, old_name: str, new_name: str) -> str:
        """Rename a character profile folder; raises FileExistsError if target already exists."""
        if self._explicit_paths:
            raise ValueError("Cannot rename profile in single-path mode.")
        old_slug = sanitize_profile_name(old_name)
        new_slug = sanitize_profile_name(new_name)
        if not new_name.strip():
            raise ValueError("Profile name cannot be empty.")
        if old_slug == new_slug:
            return self.active_profile

        existing_lower = {p.lower() for p in self.list_profiles() if p != old_slug}
        if new_slug.lower() in existing_lower:
            raise FileExistsError(
                f"A profile named '{new_slug}' already exists. Please choose a different name."
            )

        old_dir = self.profiles_dir / old_slug
        new_dir = self.profiles_dir / new_slug
        if old_dir.exists():
            old_dir.rename(new_dir)
        else:
            new_dir.mkdir(parents=True, exist_ok=True)

        self._bind_profile_paths(new_slug)
        self.gear = self._load_gear()
        self.profile = self._load_profile()
        self.blueprint = self._load_blueprint()
        return self.active_profile

    def delete_profile(self, profile_name: str) -> str:
        """Delete a profile (refuses if it is the only profile) and return the new active profile."""
        if self._explicit_paths:
            raise ValueError("Cannot delete profile in single-path mode.")
        slug = sanitize_profile_name(profile_name)
        existing = self.list_profiles()
        if len(existing) <= 1:
            raise ValueError("Cannot delete the last remaining character profile.")
        target_dir = self.profiles_dir / slug
        if target_dir.exists() and target_dir.is_dir():
            shutil.rmtree(target_dir)
        remaining = [p for p in existing if p != slug]
        next_profile = remaining[0] if remaining else "default"
        return self.switch_profile(next_profile)

    def _load_gear(self) -> EquippedGearState:
        if self.gear_path.exists():
            try:
                return EquippedGearState.model_validate_json(
                    self.gear_path.read_text(encoding="utf-8")
                )
            except Exception as exc:
                backup_corrupt_file(self.gear_path, str(exc))
        return EquippedGearState()

    def _load_profile(self) -> Optional[BuildProfile]:
        if self.profile_path.exists():
            try:
                return BuildProfile.model_validate_json(
                    self.profile_path.read_text(encoding="utf-8")
                )
            except Exception as exc:
                backup_corrupt_file(self.profile_path, str(exc))
        return None

    def _load_blueprint(self) -> Optional[BuildBlueprint]:
        if self.blueprint_path.exists():
            try:
                return BuildBlueprint.model_validate_json(
                    self.blueprint_path.read_text(encoding="utf-8")
                )
            except Exception as exc:
                backup_corrupt_file(self.blueprint_path, str(exc))
        return None

    def save(self) -> None:
        atomic_write_text(self.gear_path, self.gear.model_dump_json(indent=2))
        if self.profile is not None:
            atomic_write_text(self.profile_path, self.profile.model_dump_json(indent=2))
        if self.blueprint is not None:
            atomic_write_text(self.blueprint_path, self.blueprint.model_dump_json(indent=2))

    def apply_blueprint(self, blueprint: BuildBlueprint) -> BuildBlueprint:
        """Save a synthesized BuildBlueprint and merge its weights, skills & weapon constraints into BuildProfile."""
        self.blueprint = blueprint
        if self.profile is None:
            from poe2_overlay.core.models import CharacterSummary

            self.profile = build_heuristic_profile(CharacterSummary(), self.gear)

        if blueprint.core_skills:
            self.profile.character.skills = list(blueprint.core_skills)
        if blueprint.recommended_weights:
            self.profile.stat_weights.update(blueprint.recommended_weights)

        # Apply weapon_style constraint so Tier 1 F5 scoring strictly respects 2H vs 1H vs Bow vs Caster
        ws = (blueprint.traits.weapon_style or "").lower()
        two_h = list(TWO_HAND_DISPLAY)
        one_h = list(ONE_HAND_DISPLAY)
        shields = list(SHIELD_DISPLAY)
        ranged = list(RANGED_DISPLAY)
        caster = list(CASTER_DISPLAY)
        w1 = self.gear.slots.get("Weapon 1")
        w1_cls = w1.item.item_class if w1 else ""
        if "two" in ws or "2h" in ws:
            # In PoE 2 each 2H weapon class has exclusive skill gems: lock to equipped 2H class if present
            if w1_cls in two_h:
                other_2h = [c for c in two_h if c != w1_cls]
                self.profile.weapon_constraints.allowed_classes = [w1_cls]
                self.profile.weapon_constraints.rejected_classes = other_2h + one_h + ranged + caster + shields
            else:
                self.profile.weapon_constraints.allowed_classes = two_h
                self.profile.weapon_constraints.rejected_classes = one_h + ranged + caster + shields
        elif "one" in ws or "1h" in ws or "dual" in ws:
            self.profile.weapon_constraints.allowed_classes = one_h + (shields if "shield" in ws else [])
            self.profile.weapon_constraints.rejected_classes = two_h + ranged + caster
        elif "bow" in ws or "crossbow" in ws:
            self.profile.weapon_constraints.allowed_classes = ranged
            self.profile.weapon_constraints.rejected_classes = two_h + one_h + caster
        elif "caster" in ws or "staff" in ws or "wand" in ws:
            self.profile.weapon_constraints.allowed_classes = caster
            self.profile.weapon_constraints.rejected_classes = two_h + one_h + ranged

        self.recalculate_live_stats()
        self.save()
        return blueprint

    def get_upgrade_goals(self, limit: int = 3) -> list[str]:
        """Return top actionable build-aware upgrade goals for the In-Game HUD and Home (0 tokens)."""
        goals: list[str] = []
        profile = self.profile
        if profile is None:
            return goals

        # 1. Most urgent resistance gap
        worst_res = min(
            ("fire", "cold", "lightning"),
            key=lambda e: profile.res_gaps.get(e, 0),
        )
        worst_gap = profile.res_gaps.get(worst_res, 0)
        if worst_gap < 0:
            cur = profile.res_totals.get(worst_res, 0)
            goals.append(f"{worst_res.capitalize()} Res {cur}% ({worst_gap}%) — cap on Ring/Belt/Rune")

        # 2. Weakest equipped slots paired with Blueprint slot_targets if available
        bp_targets = self.blueprint.slot_targets if self.blueprint else {}
        for slot in profile.weakest_slots:
            if len(goals) >= limit:
                break
            targets = bp_targets.get(slot)
            if not targets and slot.startswith("Ring"):
                targets = bp_targets.get("Ring") or bp_targets.get("Ring 1") or bp_targets.get("Rings")
            if targets:
                goals.append(f"{slot}: look for {', '.join(targets[:3])}")
            else:
                eq = self.gear.slots.get(slot)
                sc = f"score {eq.slot_score:.0f}" if eq else "empty"
                goals.append(f"{slot} ({sc}): prioritize upgrade")

        return goals[:limit]

    def import_build(
        self,
        imported: BuildImportResult,
        gemini_api_key: str = "",
        gemini_model: str = "gemini-3.5-flash-lite",
    ) -> BuildProfile:
        """Load an imported build, calibrate sheet offsets, and build/synthesize BuildProfile."""
        prev_weapon1 = self.gear.slots.get("Weapon 1")
        new_slots: dict[str, EquippedSlotItem] = {}
        for slot, item in imported.equipped_items.items():
            stats = extract_item_stats(item)
            eq = EquippedSlotItem(slot=slot, item=item, stats=stats)
            eq.slot_score = _compute_slot_score(slot, eq)
            new_slots[slot] = eq

        # Preserve in-game equipped Weapon 1 if PoB2/poe.ninja export omitted a new PoE 2 weapon base
        if "Weapon 1" not in new_slots and prev_weapon1 is not None:
            new_slots["Weapon 1"] = prev_weapon1

        self.gear = EquippedGearState(slots=new_slots)

        # Calibrate base offsets if PoB/sheet totals were supplied
        gear_res = self._sum_gear_res()
        if imported.sheet_res:
            for elem in ("fire", "cold", "lightning", "chaos"):
                if elem in imported.sheet_res:
                    self.gear.base_res_offset[elem] = imported.sheet_res[elem] - gear_res[elem]

        gear_attr = self._sum_gear_attrs()
        if imported.sheet_attrs:
            for attr in ("str", "dex", "int"):
                if attr in imported.sheet_attrs:
                    self.gear.base_attr_offset[attr] = (
                        imported.sheet_attrs[attr] - gear_attr[attr]
                    )

        profile = build_heuristic_profile(imported.character, self.gear)
        if imported.attr_reqs:
            for attr in ("str", "dex", "int"):
                if attr in imported.attr_reqs:
                    profile.attr_reqs[attr] = imported.attr_reqs[attr]

        if gemini_api_key:
            profile = synthesize_profile_with_gemini(
                profile, self.gear, api_key=gemini_api_key, model_name=gemini_model
            )

        self.profile = profile
        self.recalculate_live_stats()
        self.save()
        return self.profile

    def equip_item(
        self,
        item: ParsedItem,
        slot_override: Optional[str] = None,
    ) -> tuple[str, BuildProfile]:
        """Equip an inspected item locally and recalculate resistance/attribute deltas (<1ms, 0 tokens)."""
        target_slot = slot_override or self._resolve_target_slot(item)
        if target_slot is None:
            raise ValueError(f"Item class '{item.item_class}' cannot be equipped to a gear slot.")

        stats = extract_item_stats(item)
        eq = EquippedSlotItem(slot=target_slot, item=item, stats=stats)
        eq.slot_score = _compute_slot_score(target_slot, eq)
        self.gear.slots[target_slot] = eq

        # Two-handed weapon clears off-hand slot
        if target_slot == "Weapon 1" and is_two_handed_weapon(item.item_class):
            self.gear.slots.pop("Weapon 2", None)

        if self.profile is None:
            from poe2_overlay.core.models import CharacterSummary

            self.profile = build_heuristic_profile(CharacterSummary(), self.gear)

        self.recalculate_live_stats()
        self.save()
        return target_slot, self.profile

    def clear_slot(self, slot: str) -> None:
        """Remove an item from a gear slot and recalculate live stats immediately."""
        if slot in self.gear.slots:
            del self.gear.slots[slot]
            self.recalculate_live_stats()
            self.save()

    def _resolve_target_slot(self, item: ParsedItem) -> Optional[str]:
        mapped = map_item_class_to_slot(item.item_class)
        if mapped == "Ring 1":
            # Never duplicate an already-equipped ring into the other ring slot
            for r_slot in ("Ring 1", "Ring 2"):
                eq = self.gear.slots.get(r_slot)
                if eq and (
                    eq.item.item_hash == item.item_hash
                    or (
                        item.name
                        and item.base_type
                        and item.name != item.base_type
                        and eq.item.name.lower() == item.name.lower()
                        and eq.item.base_type.lower() == item.base_type.lower()
                    )
                ):
                    return r_slot
            r1 = self.gear.slots.get("Ring 1")
            r2 = self.gear.slots.get("Ring 2")
            if r1 is None:
                return "Ring 1"
            if r2 is None:
                return "Ring 2"
            return "Ring 1" if r1.slot_score <= r2.slot_score else "Ring 2"

        if mapped == "Charm 1":
            # Never duplicate an already-equipped charm into another charm slot
            for c_slot in ("Charm 1", "Charm 2", "Charm 3"):
                eq = self.gear.slots.get(c_slot)
                if eq and (
                    eq.item.item_hash == item.item_hash
                    or (
                        item.name
                        and eq.item.name.lower() == item.name.lower()
                        and eq.item.base_type.lower() == item.base_type.lower()
                    )
                ):
                    return c_slot
            for c_slot in ("Charm 1", "Charm 2", "Charm 3"):
                if c_slot not in self.gear.slots:
                    return c_slot
            return min(
                ("Charm 1", "Charm 2", "Charm 3"),
                key=lambda s: self.gear.slots[s].slot_score,
            )
        return mapped

    def _sum_gear_res(self) -> dict[str, int]:
        totals = {"fire": 0, "cold": 0, "lightning": 0, "chaos": 0}
        for eq in self.gear.slots.values():
            totals["fire"] += eq.stats.fire_res
            totals["cold"] += eq.stats.cold_res
            totals["lightning"] += eq.stats.lightning_res
            totals["chaos"] += eq.stats.chaos_res
        return totals

    def _sum_gear_attrs(self) -> dict[str, int]:
        totals = {"str": 0, "dex": 0, "int": 0}
        for eq in self.gear.slots.values():
            totals["str"] += eq.stats.str_bonus
            totals["dex"] += eq.stats.dex_bonus
            totals["int"] += eq.stats.int_bonus
        return totals

    def _max_gear_attr_reqs(self) -> dict[str, int]:
        reqs = {"str": 0, "dex": 0, "int": 0}
        for eq in self.gear.slots.values():
            r = eq.item.requirements
            reqs["str"] = max(reqs["str"], r.str_req)
            reqs["dex"] = max(reqs["dex"], r.dex_req)
            reqs["int"] = max(reqs["int"], r.int_req)
        return reqs

    def recalculate_live_stats(self) -> None:
        if self.profile is None:
            return

        # Re-score every slot
        for slot, eq in self.gear.slots.items():
            eq.slot_score = _compute_slot_score(slot, eq)

        # Resistances
        gear_res = self._sum_gear_res()
        for elem in ("fire", "cold", "lightning", "chaos"):
            total = self.gear.base_res_offset.get(elem, 0) + gear_res[elem]
            cap = self.profile.res_caps.get(elem, 75)
            self.profile.res_totals[elem] = total
            self.profile.res_gaps[elem] = min(0, total - cap)

        # Attributes
        gear_attrs = self._sum_gear_attrs()
        gear_reqs = self._max_gear_attr_reqs()
        for attr in ("str", "dex", "int"):
            total = self.gear.base_attr_offset.get(attr, 0) + gear_attrs[attr]
            req = max(self.profile.attr_reqs.get(attr, 0), gear_reqs[attr])
            self.profile.attr_totals[attr] = total
            self.profile.attr_reqs[attr] = req
            self.profile.attr_margins[attr] = total - req

        # Weakest slots (excluding Weapon 2 if using a 2H weapon, and excluding Flasks/Charms)
        _utility_slots = {"Life Flask", "Mana Flask", "Charm 1", "Charm 2", "Charm 3"}
        w1 = self.gear.slots.get("Weapon 1")
        using_2h = bool(w1 and is_two_handed_weapon(w1.item.item_class))
        candidate_slots = [
            s
            for s in CANONICAL_SLOTS
            if s not in _utility_slots and not (using_2h and s == "Weapon 2")
        ]
        scored = [
            (s, self.gear.slots[s].slot_score if s in self.gear.slots else 0.0)
            for s in candidate_slots
        ]
        scored.sort(key=lambda pair: pair[1])
        self.profile.weakest_slots = [s for s, _ in scored[:3]]

        # Refresh dynamic local upgrade notes (preserve AI notes if synthesized)
        dynamic_notes: list[str] = []
        for elem in ("fire", "cold", "lightning"):
            gap = self.profile.res_gaps.get(elem, 0)
            if gap < 0:
                cur = self.profile.res_totals.get(elem, 0)
                dynamic_notes.append(
                    f"{elem.capitalize()} Resistance is {cur}% ({gap}% below 75% cap) — prioritize on Ring/Belt/Rune."
                )
        chaos_cur = self.profile.res_totals.get("chaos", 0)
        if chaos_cur < 35:
            dynamic_notes.append(
                f"Chaos Resistance is low ({chaos_cur}%) — look for Chaos Res on Belt, Rings, or Body Armour."
            )
        for attr in ("str", "dex", "int"):
            margin = self.profile.attr_margins.get(attr, 0)
            if margin <= 10:
                dynamic_notes.append(
                    f"Tight {attr.upper()} margin ({margin:+d} vs req {self.profile.attr_reqs[attr]}) — watch attribute swaps!"
                )

        if not self.profile.ai_synthesized or dynamic_notes:
            self.profile.upgrade_notes = dynamic_notes[:4]

        # Resolve active Keystones from allocated passive tree hashes & compute post-conversion defenses
        if self.profile.character.passive_tree.node_ids:
            resolved = resolve_passives(self.profile.character.passive_tree.node_ids)
            self.profile.active_keystones = resolved.active_keystones
        eff = compute_effective_stats(
            self.gear.slots,
            active_keystones=self.profile.active_keystones,
            base_stat_weights=self.profile.stat_weights,
            res_caps=self.profile.res_caps,
        )
        self.profile.effective_defenses = {
            "armour": eff.armour,
            "evasion": eff.evasion,
            "energy_shield": eff.energy_shield,
        }

        self.profile.profile_hash = _compute_profile_hash(self.profile, self.gear)

    def add_passive_node(self, node_id: int) -> None:
        """Add a passive node ID manually to the local tree."""
        if self.profile is None:
            return
        tree = self.profile.character.passive_tree
        if node_id not in tree.node_ids:
            tree.node_ids.append(node_id)
            tree.node_count = len(tree.node_ids)
        self.recalculate_live_stats()
        self.save()
