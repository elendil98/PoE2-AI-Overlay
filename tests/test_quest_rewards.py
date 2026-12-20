"""Unit tests for PoE 2 Quest Rewards (Acts 1–5) catalog, totals calculation, and readiness integration."""

from __future__ import annotations

from poe2_overlay.config import AppConfig
from poe2_overlay.core.models import BuildProfile, CharacterSummary, PassiveTreeSummary
from poe2_overlay.core.readiness import compute_profile_readiness
from poe2_overlay.quest_rewards import (
    POE2_QUEST_REWARDS,
    compute_quest_reward_totals,
    default_quest_rewards_state,
    format_quest_totals_summary,
)


def test_quest_rewards_catalog_and_default_totals() -> None:
    assert len(POE2_QUEST_REWARDS) == 16
    choice_count = sum(1 for q in POE2_QUEST_REWARDS if q.is_choice)
    assert choice_count == 7

    totals = compute_quest_reward_totals()
    assert totals.active_count == 16
    assert totals.total_count == 16
    assert totals.fire_res == 10
    assert totals.cold_res == 10
    assert totals.lightning_res == 10
    assert totals.spirit == 100
    assert totals.max_life == 20
    assert totals.max_life_pct == 5
    assert totals.max_mana_pct == 5
    assert totals.str_bonus == 5
    assert totals.dex_bonus == 5
    assert totals.int_bonus == 5
    assert totals.global_def_pct == 30
    assert totals.charm_slots == 1
    assert totals.charm_duration_pct == 30
    assert totals.stun_threshold_pct == 25
    assert totals.flask_life_recovery_pct == 30

    summary = format_quest_totals_summary(totals)
    assert "Fire Res +10%" in summary
    assert "Spirit +100" in summary
    assert "Str/Dex/Int +5" in summary


def test_quest_rewards_toggle_off_and_readiness_ok() -> None:
    state = default_quest_rewards_state()
    state["55625"]["enabled"] = False  # Act 5 +40 Spirit off
    state["34570"]["enabled"] = False  # Act 1 +10% Cold Res off

    totals = compute_quest_reward_totals(state)
    assert totals.active_count == 14
    assert totals.spirit == 60
    assert totals.cold_res == 0

    cfg = AppConfig()
    profile = BuildProfile(
        character=CharacterSummary(
            name="TestHero",
            level=55,
            passive_tree=PassiveTreeSummary(node_ids=[28492]),
        ),
        quest_rewards=state,
        quest_rewards_set=True,
    )
    items = compute_profile_readiness(
        config=cfg,
        profile=profile,
        blueprint=None,
        gemini_api_key_set=False,
        quest_rewards_set=True,
        quest_rewards_detail=f"{totals.active_count}/{totals.total_count} configured",
    )
    by_key = {it.key: it for it in items}
    assert by_key["quest_rewards"].status == "OK"
    assert by_key["quest_rewards"].detail == "14/16 configured"


def test_quest_rewards_choice_change_updates_totals() -> None:
    state = default_quest_rewards_state()
    base_totals = compute_quest_reward_totals(state)
    assert base_totals.stun_threshold_pct == 25
    assert base_totals.charm_duration_pct == 30
    assert base_totals.str_bonus == 5
    assert base_totals.dex_bonus == 5

    # Switch Venom Draught from Stone (Stun Threshold) to Sky (Elemental Ailment Threshold)
    state["52660"]["choice"] = "Venom Draught of the Sky"
    # Switch Clan Relics from Sun (Charm Duration) to Kabala (Charm Charges gained)
    state["22820"]["choice"] = "Kabala Clan Relic"
    # Switch Tattoo of Tawhoa from Dex (+5 Dex) to Str (+5 Str)
    state["30762"]["choice"] = "Strength Tattoo of Tawhoa"

    updated = compute_quest_reward_totals(state)
    assert updated.stun_threshold_pct == 0
    assert updated.charm_duration_pct == 0
    assert updated.charm_slots == 1
    assert updated.str_bonus == 10
    assert updated.dex_bonus == 0
