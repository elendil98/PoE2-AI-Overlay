"""Official PoE 2 permanent Campaign Quest Rewards (Acts 1–5) catalog & totals calculator."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Optional

from pydantic import BaseModel, Field


class QuestRewardEntry(BaseModel):
    act: int
    reward_id: str
    quest_name: str
    is_choice: bool = False
    default_choice: str = ""
    choices: dict[str, list[str]] = Field(default_factory=dict)
    stats: list[str] = Field(default_factory=list)

    def stats_for_choice(self, choice: str = "") -> list[str]:
        """Return stat lines for the selected choice (falling back to default_choice/stats)."""
        if self.is_choice and self.choices:
            if choice in self.choices:
                return list(self.choices[choice])
            if self.default_choice in self.choices:
                return list(self.choices[self.default_choice])
        return list(self.stats)


class QuestRewardTotals(BaseModel):
    fire_res: int = 0
    cold_res: int = 0
    lightning_res: int = 0
    spirit: int = 0
    max_life: int = 0
    max_life_pct: int = 0
    max_mana_pct: int = 0
    str_bonus: int = 0
    dex_bonus: int = 0
    int_bonus: int = 0
    global_def_pct: int = 0
    charm_slots: int = 0
    charm_duration_pct: int = 0
    stun_threshold_pct: int = 0
    flask_life_recovery_pct: int = 0
    active_count: int = 0
    total_count: int = 16


POE2_QUEST_REWARDS: tuple[QuestRewardEntry, ...] = (
    # Act 1
    QuestRewardEntry(
        act=1,
        reward_id="34570",
        quest_name="Clearfell - Head of the Winter Wolf",
        stats=["+10% to Cold Resistance"],
    ),
    QuestRewardEntry(
        act=1,
        reward_id="46213",
        quest_name="Freythorn - Gembloom Skull",
        stats=["+30 to Spirit"],
    ),
    QuestRewardEntry(
        act=1,
        reward_id="17386",
        quest_name="Ogham Manor - Candlemass' Essence",
        stats=["+20 to maximum Life"],
    ),
    # Act 2
    QuestRewardEntry(
        act=2,
        reward_id="22820",
        quest_name="Valley of the Titans - Clan Relics",
        is_choice=True,
        default_choice="Sun Clan Relic",
        choices={
            "Sun Clan Relic": ["30% increased Charm Effect Duration", "+1 Charm Slot"],
            "Kabala Clan Relic": ["30% increased Charm Charges gained", "+1 Charm Slot"],
        },
        stats=["30% increased Charm Effect Duration", "+1 Charm Slot"],
    ),
    QuestRewardEntry(
        act=2,
        reward_id="49308",
        quest_name="The Spires of Deshar - Sisters of Garukhan",
        stats=["+10% to Lightning Resistance"],
    ),
    # Act 3
    QuestRewardEntry(
        act=3,
        reward_id="52660",
        quest_name="The Venom Crypts - Venom Draught",
        is_choice=True,
        default_choice="Venom Draught of Stone",
        choices={
            "Venom Draught of Stone": ["25% increased Stun Threshold"],
            "Venom Draught of the Sky": ["25% increased Elemental Ailment Threshold"],
            "Venom Draught of Clarity": ["25% increased Mana Regeneration Rate"],
        },
        stats=["25% increased Stun Threshold"],
    ),
    QuestRewardEntry(
        act=3,
        reward_id="49123",
        quest_name="Jiquani's Machinarium - The Flame Core",
        stats=["+10% to Fire Resistance"],
    ),
    QuestRewardEntry(
        act=3,
        reward_id="14354",
        quest_name="The Azak Bog - Gemrot Skull",
        stats=["+30 to Spirit"],
    ),
    # Act 4
    QuestRewardEntry(
        act=4,
        reward_id="61963",
        quest_name="Whakapanu Island - Karui Lesson",
        is_choice=True,
        default_choice="Kaom's Lesson",
        choices={
            "Kaom's Lesson": ["30% increased Armour, Evasion and Energy Shield"],
            "Hinekora's Lesson": ["30% increased Mana Regeneration Rate"],
            "Ngamahu's Lesson": ["10% increased Attack and Cast Speed"],
        },
        stats=["30% increased Armour, Evasion and Energy Shield"],
    ),
    QuestRewardEntry(
        act=4,
        reward_id="9654",
        quest_name="Eye of Hinekora - Eye of Hinekora",
        stats=["5% increased maximum Mana"],
    ),
    QuestRewardEntry(
        act=4,
        reward_id="30762",
        quest_name="Trial of the Ancestors - Tattoo of Tawhoa",
        is_choice=True,
        default_choice="Dexterity Tattoo of Tawhoa",
        choices={
            "Dexterity Tattoo of Tawhoa": ["+5 to Dexterity"],
            "Strength Tattoo of Tawhoa": ["+5 to Strength"],
            "Intelligence Tattoo of Tawhoa": ["+5 to Intelligence"],
        },
        stats=["+5 to Dexterity"],
    ),
    QuestRewardEntry(
        act=4,
        reward_id="61559",
        quest_name="Trial of the Ancestors - Tattoo of Tasalio",
        is_choice=True,
        default_choice="Intelligence Tattoo of Tasalio",
        choices={
            "Intelligence Tattoo of Tasalio": ["+5 to Intelligence"],
            "Strength Tattoo of Tasalio": ["+5 to Strength"],
            "Dexterity Tattoo of Tasalio": ["+5 to Dexterity"],
        },
        stats=["+5 to Intelligence"],
    ),
    QuestRewardEntry(
        act=4,
        reward_id="7855",
        quest_name="Trial of the Ancestors - Tattoo of Ngamahu",
        is_choice=True,
        default_choice="Strength Tattoo of Ngamahu",
        choices={
            "Strength Tattoo of Ngamahu": ["+5 to Strength"],
            "Dexterity Tattoo of Ngamahu": ["+5 to Dexterity"],
            "Intelligence Tattoo of Ngamahu": ["+5 to Intelligence"],
        },
        stats=["+5 to Strength"],
    ),
    QuestRewardEntry(
        act=4,
        reward_id="64768",
        quest_name="Abandoned Prison - Goddess of Justice",
        is_choice=True,
        default_choice="Goddess of Justice",
        choices={
            "Goddess of Justice": ["30% increased Life Recovery from Flasks"],
            "Goddess of Wisdom": ["30% increased Mana Recovery from Flasks"],
        },
        stats=["30% increased Life Recovery from Flasks"],
    ),
    # Act 5
    QuestRewardEntry(
        act=5,
        reward_id="48343",
        quest_name="The Cisterns - Mysterious Vial",
        stats=["5% increased maximum Life"],
    ),
    QuestRewardEntry(
        act=5,
        reward_id="55625",
        quest_name="Blighted Crypt - Gemcrust Skull",
        stats=["+40 to Spirit"],
    ),
)

_RE_INT = re.compile(r"([+\-]?\d+)")


def default_quest_rewards_state() -> dict[str, dict[str, object]]:
    """Return default selections with all 16 official rewards active and set to default_choice."""
    return {
        q.reward_id: {"enabled": True, "choice": q.default_choice}
        for q in POE2_QUEST_REWARDS
    }


def _apply_stat_line(totals: QuestRewardTotals, line: str) -> None:
    low = line.lower()
    m = _RE_INT.search(line)
    val = int(m.group(1)) if m else 0
    if "fire resistance" in low:
        totals.fire_res += val
    elif "cold resistance" in low:
        totals.cold_res += val
    elif "lightning resistance" in low:
        totals.lightning_res += val
    elif "to spirit" in low:
        totals.spirit += val
    elif "to maximum life" in low:
        totals.max_life += val
    elif "increased maximum life" in low:
        totals.max_life_pct += val
    elif "increased maximum mana" in low:
        totals.max_mana_pct += val
    elif "to strength" in low:
        totals.str_bonus += val
    elif "to dexterity" in low:
        totals.dex_bonus += val
    elif "to intelligence" in low:
        totals.int_bonus += val
    elif "armour, evasion and energy shield" in low:
        totals.global_def_pct += val
    elif "charm slot" in low:
        totals.charm_slots += val
    elif "charm effect duration" in low:
        totals.charm_duration_pct += val
    elif "stun threshold" in low:
        totals.stun_threshold_pct += val
    elif "life recovery from flasks" in low:
        totals.flask_life_recovery_pct += val


def compute_quest_reward_totals(
    selections: Optional[Mapping[str, Mapping[str, object]]] = None,
) -> QuestRewardTotals:
    """Compute aggregated permanent bonuses from saved quest reward selections."""
    state = selections if selections else default_quest_rewards_state()
    totals = QuestRewardTotals(total_count=len(POE2_QUEST_REWARDS))
    for q in POE2_QUEST_REWARDS:
        entry = state.get(q.reward_id)
        if entry is None:
            continue
        if not bool(entry.get("enabled", False)):
            continue
        totals.active_count += 1
        selected_choice = str(entry.get("choice", "") or "").strip()
        for line in q.stats_for_choice(selected_choice):
            _apply_stat_line(totals, line)
    return totals


def format_quest_totals_summary(totals: QuestRewardTotals) -> str:
    """Format a compact one-line summary of active Quest Rewards bonuses."""
    parts: list[str] = []
    if totals.fire_res:
        parts.append(f"Fire Res {totals.fire_res:+d}%")
    if totals.cold_res:
        parts.append(f"Cold Res {totals.cold_res:+d}%")
    if totals.lightning_res:
        parts.append(f"Lightning Res {totals.lightning_res:+d}%")
    if totals.spirit:
        parts.append(f"Spirit {totals.spirit:+d}")
    if totals.max_life or totals.max_life_pct:
        if totals.max_life and totals.max_life_pct:
            parts.append(f"Life {totals.max_life:+d} ({totals.max_life_pct:+d}%)")
        elif totals.max_life:
            parts.append(f"Life {totals.max_life:+d}")
        else:
            parts.append(f"Life {totals.max_life_pct:+d}%")
    if totals.max_mana_pct:
        parts.append(f"Mana {totals.max_mana_pct:+d}%")
    if totals.str_bonus or totals.dex_bonus or totals.int_bonus:
        if totals.str_bonus == totals.dex_bonus == totals.int_bonus:
            parts.append(f"Str/Dex/Int {totals.str_bonus:+d}")
        else:
            parts.append(f"Str {totals.str_bonus:+d} Dex {totals.dex_bonus:+d} Int {totals.int_bonus:+d}")
    if totals.global_def_pct:
        parts.append(f"Global Def {totals.global_def_pct:+d}%")
    if totals.charm_slots:
        parts.append(f"Charm Slot {totals.charm_slots:+d}")
    if totals.charm_duration_pct:
        parts.append(f"Charm Dur {totals.charm_duration_pct:+d}%")
    if totals.stun_threshold_pct:
        parts.append(f"Stun Thr {totals.stun_threshold_pct:+d}%")
    if totals.flask_life_recovery_pct:
        parts.append(f"Flask Life Rec {totals.flask_life_recovery_pct:+d}%")
    return " · ".join(parts) or "No active quest rewards selected"
