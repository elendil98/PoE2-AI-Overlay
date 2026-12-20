"""Pure Profile Readiness checklist evaluator for the Home dashboard."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

from poe2_overlay.config import AppConfig
from poe2_overlay.core.models import BuildBlueprint, BuildProfile

ReadinessStatus = Literal["OK", "Missing", "Optional"]


@dataclass(frozen=True)
class ReadinessItem:
    key: str
    label: str
    status: ReadinessStatus
    detail: str
    action_label: str = ""
    target_tab_index: Optional[int] = None  # 1=My Gear, 2=Build & Guides, 4=Settings


def compute_profile_readiness(
    *,
    config: AppConfig,
    profile: Optional[BuildProfile],
    blueprint: Optional[BuildBlueprint],
    gemini_api_key_set: bool,
    ggg_synced: bool = False,
    target_node_ids: Optional[list[int]] = None,
    quest_rewards_set: bool = False,
    quest_rewards_detail: str = "",
) -> list[ReadinessItem]:
    """Compute real-time Profile Readiness items without any UI/Qt dependencies."""
    items: list[ReadinessItem] = []

    # 1. Build Import (PoB2 Code)
    has_nodes = bool(profile is not None and profile.character.passive_tree.node_ids)
    has_char = bool(profile is not None and profile.character.source in ("pob2", "poeninja"))
    if has_nodes or has_char:
        node_cnt = len(profile.character.passive_tree.node_ids) if profile is not None else 0
        items.append(
            ReadinessItem(
                key="build_import",
                label="Build Import (PoB2 Code)",
                status="OK",
                detail=f"Imported ({node_cnt} nodes)",
            )
        )
    else:
        items.append(
            ReadinessItem(
                key="build_import",
                label="Build Import (PoB2 Code)",
                status="Missing",
                detail="Copy PoB2 code from poe.ninja and click 'Paste PoB Code' in My Gear",
                action_label="My Gear",
                target_tab_index=1,
            )
        )

    # 2. Passive Tree & Keystones
    node_count = len(profile.character.passive_tree.node_ids) if profile is not None else 0
    keystones = list(profile.active_keystones) if profile is not None else []
    if node_count > 0:
        ks_txt = f" • Keystones: {', '.join(keystones[:2])}" if keystones else ""
        items.append(
            ReadinessItem(
                key="passive_tree",
                label="Passive Tree & Keystones",
                status="OK",
                detail=f"{node_count} nodes{ks_txt}",
            )
        )
    else:
        items.append(
            ReadinessItem(
                key="passive_tree",
                label="Passive Tree & Keystones",
                status="Missing",
                detail="Import PoB2 code or sync GGG for Keystone detection",
                action_label="My Gear",
                target_tab_index=1,
            )
        )

    # 3. Build Target / Blueprint
    if blueprint is not None:
        items.append(
            ReadinessItem(
                key="blueprint",
                label="Build Target / Blueprint",
                status="OK",
                detail=f"{blueprint.mode.capitalize()} mode active (vs Build enabled)",
            )
        )
    else:
        items.append(
            ReadinessItem(
                key="blueprint",
                label="Build Target / Blueprint",
                status="Missing",
                detail="Without it, 'vs Build' scoring misses slot goals",
                action_label="Build & Guides",
                target_tab_index=2,
            )
        )

    # 4. Progression Roadmap (Optional)
    has_target_tree = bool(target_node_ids) or bool(
        blueprint is not None and blueprint.verified_notables
    )
    if has_target_tree:
        items.append(
            ReadinessItem(
                key="roadmap",
                label="Progression Roadmap",
                status="OK",
                detail="Target tree active — diff ready in Build & Guides",
            )
        )
    else:
        items.append(
            ReadinessItem(
                key="roadmap",
                label="Progression Roadmap",
                status="Optional",
                detail="Synthesize a Blueprint to enable Passive Tree Diff",
                action_label="Build & Guides",
                target_tab_index=2,
            )
        )

    # 5. Gemini API Key
    if gemini_api_key_set:
        items.append(
            ReadinessItem(
                key="gemini_key",
                label="Gemini API Key",
                status="OK",
                detail=f"Tier 2 AI enabled ({config.ai.model})",
            )
        )
    else:
        items.append(
            ReadinessItem(
                key="gemini_key",
                label="Gemini API Key",
                status="Optional",
                detail="Not set — running Tier 1 local rules only",
                action_label="Settings",
                target_tab_index=4,
            )
        )

    # 6. Quest Rewards
    if quest_rewards_set:
        items.append(
            ReadinessItem(
                key="quest_rewards",
                label="Quest Rewards",
                status="OK",
                detail=quest_rewards_detail or "Configured and included as profile context",
            )
        )
    else:
        items.append(
            ReadinessItem(
                key="quest_rewards",
                label="Quest Rewards",
                status="Optional",
                detail="Not included in PoB2 export — configure in Build & Guides → Quests",
                action_label="Build & Guides",
                target_tab_index=2,
            )
        )

    # 7. Verification Mode
    eff_mode = (
        config.ai_judge_mode
        if config.ai_judge_mode in ("recorder", "live")
        else ("live" if config.ai_judge_enabled else "off")
    )
    if eff_mode == "recorder":
        items.append(
            ReadinessItem(
                key="verification_mode",
                label="Verification Mode",
                status="OK",
                detail="Offline Recorder only (recommended for Free Tier)",
            )
        )
    elif eff_mode == "live":
        items.append(
            ReadinessItem(
                key="verification_mode",
                label="Verification Mode",
                status="OK",
                detail="Live AI Judge active (uses API quota in-game)",
            )
        )
    else:
        items.append(
            ReadinessItem(
                key="verification_mode",
                label="Verification Mode",
                status="Optional",
                detail="Off — 'Offline Recorder only' recommended for Free Tier",
                action_label="Settings",
                target_tab_index=4,
            )
        )

    return items
