"""Unit tests for the pure compute_profile_readiness helper."""

from __future__ import annotations

from poe2_overlay.config import AppConfig
from poe2_overlay.core.models import (
    BuildBlueprint,
    BuildProfile,
    CharacterSummary,
    PassiveTreeSummary,
    RecommendedPassiveNode,
)
from poe2_overlay.core.readiness import compute_profile_readiness


def test_compute_profile_readiness_empty_profile() -> None:
    cfg = AppConfig()
    items = compute_profile_readiness(
        config=cfg,
        profile=None,
        blueprint=None,
        gemini_api_key_set=False,
    )
    by_key = {it.key: it for it in items}
    assert by_key["build_import"].status == "Missing"
    assert "PoB2" in by_key["build_import"].label
    assert by_key["passive_tree"].status == "Missing"
    assert by_key["blueprint"].status == "Missing"
    assert "vs Build" in by_key["blueprint"].detail
    assert by_key["roadmap"].status == "Optional"
    assert by_key["gemini_key"].status == "Optional"
    assert by_key["quest_rewards"].status == "Optional"
    assert by_key["verification_mode"].status == "Optional"
    assert "Offline Recorder" in by_key["verification_mode"].detail


def test_compute_profile_readiness_fully_configured_profile() -> None:
    cfg = AppConfig(
        poeninja_profile_url="https://poe.ninja/poe2/profile/TestAccount-0001/standard/character/TestHero",
        ai_judge_mode="recorder",
    )
    profile = BuildProfile(
        character=CharacterSummary(
            name="TestHero",
            level=55,
            passive_tree=PassiveTreeSummary(node_ids=[28492, 116]),
        ),
        active_keystones=["Iron Reflexes"],
    )
    blueprint = BuildBlueprint(
        mode="flexible",
        summary="Test blueprint",
        verified_notables=[RecommendedPassiveNode(id=116, name="Insightfulness")],
    )
    items = compute_profile_readiness(
        config=cfg,
        profile=profile,
        blueprint=blueprint,
        gemini_api_key_set=True,
        quest_rewards_set=True,
    )
    assert all(it.status == "OK" for it in items)
    by_key = {it.key: it for it in items}
    assert "Iron Reflexes" in by_key["passive_tree"].detail
    assert "Offline Recorder" in by_key["verification_mode"].detail
