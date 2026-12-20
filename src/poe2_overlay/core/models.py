"""Core domain models for PoE 2 items and evaluation results."""

from __future__ import annotations

from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field


class ItemRarity(str, Enum):
    NORMAL = "Normal"
    MAGIC = "Magic"
    RARE = "Rare"
    UNIQUE = "Unique"
    CURRENCY = "Currency"
    GEM = "Gem"
    QUEST = "Quest"
    UNKNOWN = "Unknown"


class ModType(str, Enum):
    IMPLICIT = "implicit"
    EXPLICIT = "explicit"
    UNIQUE = "unique"
    RUNE = "rune"
    ENCHANT = "enchant"
    FRACTURED = "fractured"
    DESECRATED = "desecrated"
    CRAFTED = "crafted"


class DamageRange(BaseModel):
    min_dmg: float
    max_dmg: float

    @property
    def average(self) -> float:
        return (self.min_dmg + self.max_dmg) / 2.0


class WeaponStats(BaseModel):
    physical: Optional[DamageRange] = None
    fire: Optional[DamageRange] = None
    cold: Optional[DamageRange] = None
    lightning: Optional[DamageRange] = None
    chaos: Optional[DamageRange] = None
    attacks_per_second: Optional[float] = None
    critical_hit_chance: Optional[float] = None
    weapon_range: Optional[float] = None

    # Computed DPS values (populated by dps_calc)
    pdps: float = 0.0
    edps: float = 0.0
    fire_dps: float = 0.0
    cold_dps: float = 0.0
    lightning_dps: float = 0.0
    chaos_dps: float = 0.0
    total_dps: float = 0.0


class DefenseStats(BaseModel):
    armour: int = 0
    evasion: int = 0
    energy_shield: int = 0
    block_chance: int = 0
    spirit: int = 0


class ItemRequirements(BaseModel):
    level: int = 0
    str_req: int = 0
    dex_req: int = 0
    int_req: int = 0


class ItemMod(BaseModel):
    text: str
    mod_type: ModType = ModType.EXPLICIT
    tier: Optional[int] = None
    affix_kind: Optional[str] = None  # "P" (Prefix) | "S" (Suffix)


class ParsedItem(BaseModel):
    raw_text: str
    item_hash: str
    item_class: str
    rarity: ItemRarity = ItemRarity.UNKNOWN
    name: str = ""
    base_type: str = ""
    item_level: int = 0
    quality: int = 0
    sockets: int = 0
    weapon: Optional[WeaponStats] = None
    defenses: Optional[DefenseStats] = None
    requirements: ItemRequirements = Field(default_factory=ItemRequirements)
    mods: list[ItemMod] = Field(default_factory=list)
    corrupted: bool = False
    unidentified: bool = False
    mirrored: bool = False
    is_bejewelled: bool = False

    @property
    def display_title(self) -> str:
        if self.name and self.base_type and self.name != self.base_type:
            return f"{self.name} — {self.base_type}"
        return self.name or self.base_type or self.item_class

    @property
    def implicit_mods(self) -> list[str]:
        return [m.text for m in self.mods if m.mod_type == ModType.IMPLICIT]

    @property
    def rune_mods(self) -> list[str]:
        return [m.text for m in self.mods if m.mod_type == ModType.RUNE]

    @property
    def explicit_mods(self) -> list[str]:
        return [
            m.text
            for m in self.mods
            if m.mod_type
            in (ModType.EXPLICIT, ModType.FRACTURED, ModType.DESECRATED, ModType.CRAFTED)
        ]


class Verdict(str, Enum):
    EQUIP = "EQUIP"
    CRAFT = "CRAFT / REGAL"
    SIDEGRADE = "SIDEGRADE"
    TRADE = "KEEP FOR TRADE"
    SALVAGE = "SALVAGE"
    DISENCHANT = "DISENCHANT"
    SELL = "SELL (GOLD)"
    EQUIPPED = "CURRENTLY EQUIPPED"
    INFO = "ITEM ANALYSIS"


class EvalResult(BaseModel):
    verdict: Verdict = Verdict.INFO
    summary: str = ""
    comparison_badge: Optional[str] = None  # e.g. "+28% UPGRADE vs Loath Needle"
    vs_equip_pct: Optional[int] = None
    vs_build_pct: Optional[int] = None
    build_fit_reasons: list[str] = Field(default_factory=list)
    stat_deltas: list[str] = Field(default_factory=list)
    potential_note: Optional[str] = None  # e.g. "With 2x Desert Rune (+24% Fire Res): becomes UPGRADE"
    trade_hint: Optional[str] = None
    source: str = "parser"  # "cache" | "local" | "ai" | "parser"
    score: Optional[float] = None
    tokens_used: int = 0


# Build Sync & Equipped Gear Models (Phase 2)

CANONICAL_SLOTS: list[str] = [
    "Weapon 1",
    "Weapon 2",
    "Helmet",
    "Body Armour",
    "Gloves",
    "Boots",
    "Amulet",
    "Ring 1",
    "Ring 2",
    "Belt",
    "Life Flask",
    "Mana Flask",
    "Charm 1",
    "Charm 2",
    "Charm 3",
]


class ExtractedItemStats(BaseModel):
    max_life: int = 0
    fire_res: int = 0
    cold_res: int = 0
    lightning_res: int = 0
    chaos_res: int = 0
    str_bonus: int = 0
    dex_bonus: int = 0
    int_bonus: int = 0
    movement_speed: int = 0
    attack_speed_pct: int = 0
    spirit: int = 0
    extra_stats: dict[str, float] = Field(default_factory=dict)
    unknown_mods: list[str] = Field(default_factory=list)


class EquippedSlotItem(BaseModel):
    slot: str
    item: ParsedItem
    stats: ExtractedItemStats = Field(default_factory=ExtractedItemStats)
    slot_score: float = 0.0


class PassiveTreeSummary(BaseModel):
    node_ids: list[int] = Field(default_factory=list)
    node_count: int = 0
    tree_version: str = ""
    tree_hash: str = ""


class CharacterSummary(BaseModel):
    name: str = "Unnamed Exile"
    char_class: str = "Duelist"
    ascendancy: str = ""
    level: int = 1
    archetype: str = ""
    source: str = "manual"  # "pob2" | "poeninja" | "manual" | "sample"
    source_ref: str = ""
    skills: list[str] = Field(default_factory=list)
    passive_tree: PassiveTreeSummary = Field(default_factory=PassiveTreeSummary)


class WeaponConstraints(BaseModel):
    allowed_classes: list[str] = Field(default_factory=list)
    rejected_classes: list[str] = Field(default_factory=list)


class BuildProfile(BaseModel):
    profile_hash: str = ""
    character: CharacterSummary = Field(default_factory=CharacterSummary)
    weapon_constraints: WeaponConstraints = Field(default_factory=WeaponConstraints)
    stat_weights: dict[str, float] = Field(default_factory=dict)
    res_caps: dict[str, int] = Field(
        default_factory=lambda: {"fire": 75, "cold": 75, "lightning": 75, "chaos": 75}
    )
    res_totals: dict[str, int] = Field(
        default_factory=lambda: {"fire": 0, "cold": 0, "lightning": 0, "chaos": 0}
    )
    res_gaps: dict[str, int] = Field(
        default_factory=lambda: {"fire": -75, "cold": -75, "lightning": -75, "chaos": -75}
    )
    attr_totals: dict[str, int] = Field(
        default_factory=lambda: {"str": 0, "dex": 0, "int": 0}
    )
    attr_reqs: dict[str, int] = Field(
        default_factory=lambda: {"str": 0, "dex": 0, "int": 0}
    )
    attr_margins: dict[str, int] = Field(
        default_factory=lambda: {"str": 0, "dex": 0, "int": 0}
    )
    weakest_slots: list[str] = Field(default_factory=list)
    upgrade_notes: list[str] = Field(default_factory=list)
    active_keystones: list[str] = Field(default_factory=list)
    effective_defenses: dict[str, int] = Field(default_factory=dict)
    quest_rewards: dict[str, dict[str, object]] = Field(default_factory=dict)
    quest_rewards_set: bool = False
    poeninja_url: str = ""
    ai_synthesized: bool = False


class EquippedGearState(BaseModel):
    slots: dict[str, EquippedSlotItem] = Field(default_factory=dict)
    # Offsets from passive tree, charms, quests, and campaign resistance penalties
    base_res_offset: dict[str, int] = Field(
        default_factory=lambda: {"fire": -40, "cold": -40, "lightning": -40, "chaos": 0}
    )
    base_attr_offset: dict[str, int] = Field(
        default_factory=lambda: {"str": 50, "dex": 50, "int": 30}
    )


# Build Advisor & Reference Guides Models

GuidanceMode = Literal["strict", "flexible"]


class ReferenceBuild(BaseModel):
    title: str
    url: str
    source: str = ""
    summary: str = ""
    is_directory: bool = False


class BuildTraits(BaseModel):
    weapon_style: str = "Two-Handed"
    damage_types: list[str] = Field(default_factory=list)
    ailments: list[str] = Field(default_factory=list)
    defenses: list[str] = Field(default_factory=list)
    excluded_traits: list[str] = Field(default_factory=list)


class RecommendedPassiveNode(BaseModel):
    id: int = 0
    name: str
    region: str = ""
    reason: str = ""


class BuildBlueprint(BaseModel):
    mode: GuidanceMode = "flexible"
    core_skills: list[str] = Field(default_factory=list)
    reference_builds: list[ReferenceBuild] = Field(default_factory=list)
    summary: str = ""
    traits: BuildTraits = Field(default_factory=BuildTraits)
    passive_priorities: list[str] = Field(default_factory=list)
    key_passive_nodes: list[str] = Field(default_factory=list)
    verified_notables: list[RecommendedPassiveNode] = Field(default_factory=list)
    slot_targets: dict[str, list[str]] = Field(default_factory=dict)
    key_uniques: list[str] = Field(default_factory=list)
    recommended_weights: dict[str, float] = Field(default_factory=dict)

