"""3-Tier Hybrid Item Evaluation Orchestrator (Cache -> Local Rules -> Compact AI)."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Optional

from poe2_overlay.ai.base import (
    AIProvider,
    ai_craft_to_eval_result,
    ai_response_to_eval_result,
)
from poe2_overlay.ai.gemini_provider import GeminiProvider
from poe2_overlay.ai.openai_compat import OpenAICompatProvider
from poe2_overlay.ai.prompts import (
    CRAFT_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    build_compact_craft_payload,
    build_compact_eval_payload,
)
from poe2_overlay.config import AppConfig, get_gemini_api_key
from poe2_overlay.core.cache import EvalCache
from poe2_overlay.core.local_rules import (
    evaluate_locally,
    get_progression_stage,
    pick_disposal_verdict,
)
from poe2_overlay.core.models import EvalResult, ItemRarity, ParsedItem, Verdict
from poe2_overlay.core.stat_extractor import is_two_handed_weapon, is_weapon_class, map_item_class_to_slot
from poe2_overlay.sync.gear_manager import GearManager

logger = logging.getLogger("poe2_overlay.evaluator")


@dataclass
class FastEvalOutcome:
    result: EvalResult
    needs_ai: bool = False
    target_slot: Optional[str] = None


class ItemEvaluator:
    """Orchestrates Tier 0 (SQLite Cache), Tier 1 (Local Rules), and Tier 2 (AI Smart)."""

    def __init__(
        self,
        config: AppConfig,
        gear_manager: GearManager,
        cache: Optional[EvalCache] = None,
        provider_override: Optional[AIProvider] = None,
    ) -> None:
        self.config = config
        self.gear_manager = gear_manager
        self.cache = cache or EvalCache()
        self._provider_override = provider_override

        self.session_tokens_used: int = 0
        self.session_ai_calls: int = 0
        self.session_zero_token_hits: int = 0

    def update_config(self, new_config: AppConfig) -> None:
        self.config = new_config

    def _get_profile_hash(self) -> str:
        if self.gear_manager.profile and self.gear_manager.profile.profile_hash:
            return self.gear_manager.profile.profile_hash
        return "no_profile"

    def _build_provider(self) -> Optional[AIProvider]:
        if self._provider_override is not None:
            return self._provider_override

        ai_cfg = self.config.ai
        if ai_cfg.provider == "gemini":
            key = get_gemini_api_key()
            if not key:
                return None
            return GeminiProvider(
                api_key=key,
                model=ai_cfg.model,
                timeout_seconds=ai_cfg.timeout_seconds,
            )
        if ai_cfg.provider == "openai":
            key = os.environ.get("OPENAI_API_KEY", "").strip()
            if not key:
                return None
            return OpenAICompatProvider(
                base_url="https://api.openai.com/v1",
                model=ai_cfg.model,
                api_key=key,
                provider_name="openai",
                timeout_seconds=ai_cfg.timeout_seconds,
            )
        if ai_cfg.provider == "ollama":
            return OpenAICompatProvider(
                base_url=ai_cfg.ollama_base_url,
                model=ai_cfg.model,
                api_key="",
                provider_name="ollama",
                timeout_seconds=ai_cfg.timeout_seconds,
            )
        return None

    def evaluate_fast(self, item: ParsedItem) -> FastEvalOutcome:
        """Run Tier 0 (Cache) and Tier 1 (Local Rules) synchronously (<1ms, 0 tokens)."""
        profile_hash = self._get_profile_hash()

        # Tier 0: SQLite Cache
        cached = self.cache.get(item.item_hash, profile_hash)
        if cached is not None:
            self.session_zero_token_hits += 1
            return FastEvalOutcome(result=cached, needs_ai=False)

        # Tier 1: Deterministic Local Rules
        decision = evaluate_locally(
            item=item,
            profile=self.gear_manager.profile,
            gear=self.gear_manager.gear,
        )

        if not decision.needs_ai:
            self.session_zero_token_hits += 1
            self.cache.put(
                item_hash=item.item_hash,
                profile_hash=profile_hash,
                item_title=item.display_title,
                item_class=item.item_class,
                result=decision.result,
            )
            return FastEvalOutcome(
                result=decision.result,
                needs_ai=False,
                target_slot=decision.target_slot,
            )

        return FastEvalOutcome(
            result=decision.result,
            needs_ai=True,
            target_slot=decision.target_slot,
        )

    def evaluate_ai(
        self,
        item: ParsedItem,
        target_slot: Optional[str],
        fallback_result: EvalResult,
    ) -> EvalResult:
        """Run Tier 2 (Compact AI Smart) — intended to be called from a background QThread."""
        profile = self.gear_manager.profile
        if profile is None:
            return fallback_result

        provider = self._build_provider()
        if provider is None:
            return EvalResult(
                verdict=fallback_result.verdict,
                summary=(
                    f"{fallback_result.summary} "
                    "(Add your Gemini API key in Settings to enable AI nuance & market checks.)"
                ),
                trade_hint=fallback_result.trade_hint,
                source="local",
                score=fallback_result.score,
                tokens_used=0,
            )

        equipped = self.gear_manager.gear.slots.get(target_slot) if target_slot else None
        payload_json = build_compact_eval_payload(
            item=item,
            profile=profile,
            equipped_slot=equipped,
            blueprint=self.gear_manager.blueprint,
            target_slot=target_slot,
        )

        try:
            ai_resp, tokens = provider.evaluate_item(SYSTEM_PROMPT, payload_json)
            result = ai_response_to_eval_result(
                parsed=ai_resp,
                provider_name=provider.name,
                tokens_used=tokens,
                score=fallback_result.score,
                comparison_badge=fallback_result.comparison_badge,
                stat_deltas=fallback_result.stat_deltas,
            )
            # Guard against LLM ambiguity: if AI provided a market build tag, it means TRADE (player market), not vendor
            if result.verdict == Verdict.SELL and result.trade_hint:
                result.verdict = Verdict.TRADE
            # Route AI "SELL" (vendor trash) decisions through deterministic PoE 2 Salvage / Disenchant / Sell rules
            if result.verdict == Verdict.SELL:
                stage = get_progression_stage(profile.character.level)
                disp_verdict, disp_note = pick_disposal_verdict(item, stage)
                result.verdict = disp_verdict
                if disp_verdict in (Verdict.SALVAGE, Verdict.DISENCHANT):
                    result.summary = f"{result.summary} {disp_note}".strip()
            self.session_ai_calls += 1
            self.session_tokens_used += tokens
            self.cache.put(
                item_hash=item.item_hash,
                profile_hash=self._get_profile_hash(),
                item_title=item.display_title,
                item_class=item.item_class,
                result=result,
            )
            return result
        except Exception as exc:
            logger.warning("Tier 2 AI evaluation failed: %s", exc)
            return EvalResult(
                verdict=fallback_result.verdict,
                summary=f"AI unavailable ({type(exc).__name__}). Local estimate: {fallback_result.summary}",
                trade_hint=fallback_result.trade_hint,
                source="local",
                score=fallback_result.score,
                tokens_used=0,
            )

    def _build_craft_state(self, item: ParsedItem, slot_name: Optional[str]) -> dict[str, object]:
        """Compute deterministic PoE 2 crafting state (open affixes, sockets, quality, best rune)."""
        cls_low = item.item_class.lower()
        if is_two_handed_weapon(cls_low) or "body" in cls_low:
            max_sockets = 2
        elif (
            is_weapon_class(cls_low)
            or any(k in cls_low for k in ("helmet", "glove", "boot", "shield", "targe", "buckler", "foci", "focus"))
        ):
            max_sockets = 1
        else:
            max_sockets = 0

        can_quality = is_weapon_class(cls_low) or any(
            k in cls_low
            for k in ("body", "helmet", "glove", "boot", "shield", "targe", "buckler", "foci", "focus", "flask")
        )
        explicit_count = len(item.explicit_mods)
        max_mods = 2 if item.rarity == ItemRarity.MAGIC else (6 if item.rarity == ItemRarity.RARE else 0)
        open_affixes = max(0, max_mods - explicit_count)
        known_p = sum(1 for m in item.mods if m.affix_kind == "P")
        known_s = sum(1 for m in item.mods if m.affix_kind == "S")

        # Suggest best Rune based on live res gaps or weapon type
        best_rune = ""
        profile = self.gear_manager.profile
        if max_sockets > 0:
            if is_weapon_class(cls_low):
                best_rune = "Iron Rune (+20% Phys) or Storm Rune (Lightning)"
            elif profile is not None:
                worst = min(("fire", "cold", "lightning"), key=lambda e: profile.res_gaps.get(e, 0))
                if profile.res_gaps.get(worst, 0) < 0:
                    rune_map = {
                        "fire": "Desert Rune (+12% Fire Res)",
                        "cold": "Glacial Rune (+12% Cold Res)",
                        "lightning": "Storm Rune (+12% Lightning Res)",
                    }
                    best_rune = rune_map[worst]
                else:
                    best_rune = "Iron Rune (+20% Armour/Evasion)"

        state: dict[str, object] = {
            "slot": slot_name or map_item_class_to_slot(item.item_class) or item.item_class,
            "mods": explicit_count,
            "max_mods": max_mods,
            "open": open_affixes,
            "qual": item.quality,
            "can_qual": can_quality and item.quality < 20,
            "sock": item.sockets,
            "max_sock": max_sockets,
            "rune": best_rune,
        }
        if known_p or known_s:
            state["p_used"] = known_p
            state["s_used"] = known_s
        return state

    def advise_craft_fast(self, item: ParsedItem, slot_name: Optional[str] = None) -> FastEvalOutcome:
        """Tier 0/1 Crafting Advisor for an equipped item (0 tokens for Cache, Corrupted, Unique, Normal)."""
        profile_hash = self._get_profile_hash()
        cache_key = f"craft:{item.item_hash}"

        cached = self.cache.get(cache_key, profile_hash)
        if cached is not None:
            self.session_zero_token_hits += 1
            return FastEvalOutcome(result=cached, needs_ai=False, target_slot=slot_name)

        slot = slot_name or map_item_class_to_slot(item.item_class)
        slot_tag = f" ({slot})" if slot else ""

        if item.corrupted:
            res = EvalResult(
                verdict=Verdict.INFO,
                comparison_badge=f"CRAFT ADVICE{slot_tag}: CORRUPTED",
                summary="Item is Corrupted — cannot be modified with Orbs, Quality, or Artificer's Orbs (only existing Rune sockets can be replaced).",
                source="local",
                tokens_used=0,
            )
            self.session_zero_token_hits += 1
            return FastEvalOutcome(result=res, needs_ai=False, target_slot=slot)

        state = self._build_craft_state(item, slot)
        missing_sock = int(state["max_sock"]) - int(state["sock"])
        can_qual = bool(state["can_qual"])
        rune_hint = str(state["rune"] or "")

        if item.rarity == ItemRarity.UNIQUE:
            steps: list[str] = []
            if can_qual:
                qual_orb = "Blacksmith's Whetstone" if is_weapon_class(item.item_class) else "Armourer's Scrap"
                steps.append(f"Quality to +20% ({qual_orb})")
            if missing_sock > 0:
                steps.append(f"Artificer's Orb ({missing_sock} socket) + {rune_hint}")
            if steps:
                res = EvalResult(
                    verdict=Verdict.CRAFT,
                    comparison_badge=f"CRAFT ADVICE{slot_tag}: SOCKET / QUALITY",
                    summary=f"Unique item cannot use Crafting Orbs, but you can safely upgrade it: {'; '.join(steps)}.",
                    trade_hint=" + ".join(steps),
                    source="local",
                    tokens_used=0,
                )
            else:
                res = EvalResult(
                    verdict=Verdict.INFO,
                    comparison_badge=f"CRAFT ADVICE{slot_tag}: MAXED UNIQUE",
                    summary="Unique item already has max quality/sockets — cannot be modified with Augmentation, Regal, Exalted, or Chaos Orbs.",
                    source="local",
                    tokens_used=0,
                )
            self.session_zero_token_hits += 1
            return FastEvalOutcome(result=res, needs_ai=False, target_slot=slot)

        if item.rarity == ItemRarity.NORMAL:
            res = EvalResult(
                verdict=Verdict.CRAFT,
                comparison_badge=f"CRAFT ADVICE{slot_tag}: SAFE CRAFT",
                summary="Normal (White) equipped item — safely upgrade with Orb of Transmutation, then Orb of Augmentation (and Regal Orb if rolls are good).",
                trade_hint="Transmutation -> Augmentation Orb",
                source="local",
                tokens_used=0,
            )
            self.session_zero_token_hits += 1
            return FastEvalOutcome(result=res, needs_ai=False, target_slot=slot)

        # Magic / Rare non-corrupted -> build local fallback and escalate to Gemini AI for build-aware orb advice
        open_aff = int(state["open"])
        local_tips: list[str] = []
        if item.rarity == ItemRarity.MAGIC:
            local_tips.append("Orb of Augmentation (0 risk)" if open_aff > 0 else "Regal Orb to promote to Rare (0 risk)")
        elif open_aff > 0:
            local_tips.append(f"{open_aff} open affix slot(s) for Exalted Orb (0 risk)")
        else:
            local_tips.append("6/6 affixes full — Chaos Orb is risky (removes 1 random mod)")
        if missing_sock > 0:
            local_tips.append(f"Artificer's Orb + {rune_hint}")
        if can_qual:
            local_tips.append("Quality up to +20%")

        fallback = EvalResult(
            verdict=Verdict.CRAFT if (open_aff > 0 or missing_sock > 0) else Verdict.SIDEGRADE,
            comparison_badge=f"CRAFT ADVICE{slot_tag}",
            summary="; ".join(local_tips) + ".",
            trade_hint=local_tips[0] if local_tips else None,
            source="local",
            tokens_used=0,
        )
        return FastEvalOutcome(result=fallback, needs_ai=True, target_slot=slot)

    def advise_craft_ai(
        self,
        item: ParsedItem,
        slot_name: Optional[str],
        fallback_result: EvalResult,
    ) -> EvalResult:
        """Tier 2 Gemini Crafting Advisor for an equipped Magic/Rare item (~170-220 tokens, cached)."""
        profile = self.gear_manager.profile
        if profile is None:
            return fallback_result

        provider = self._build_provider()
        if provider is None:
            return EvalResult(
                verdict=fallback_result.verdict,
                comparison_badge=fallback_result.comparison_badge,
                summary=f"{fallback_result.summary} (Add your Gemini API key in Settings for AI crafting advice.)",
                trade_hint=fallback_result.trade_hint,
                source="local",
                tokens_used=0,
            )

        state = self._build_craft_state(item, slot_name)
        payload_json = build_compact_craft_payload(
            item=item,
            profile=profile,
            craft_state=state,
            blueprint=self.gear_manager.blueprint,
            slot_name=slot_name,
        )

        try:
            ai_resp, tokens = provider.advise_craft(CRAFT_SYSTEM_PROMPT, payload_json)
            result = ai_craft_to_eval_result(
                parsed=ai_resp,
                provider_name=provider.name,
                tokens_used=tokens,
                slot_name=slot_name,
            )
            self.session_ai_calls += 1
            self.session_tokens_used += tokens
            self.cache.put(
                item_hash=f"craft:{item.item_hash}",
                profile_hash=self._get_profile_hash(),
                item_title=item.display_title,
                item_class=item.item_class,
                result=result,
            )
            return result
        except Exception as exc:
            logger.warning("Tier 2 Craft Advice AI failed: %s", exc)
            return EvalResult(
                verdict=fallback_result.verdict,
                comparison_badge=fallback_result.comparison_badge,
                summary=f"AI unavailable ({type(exc).__name__}). Local craft estimate: {fallback_result.summary}",
                trade_hint=fallback_result.trade_hint,
                source="local",
                tokens_used=0,
            )
