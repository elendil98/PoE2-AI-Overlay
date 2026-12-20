"""3-Tier Hybrid Item Evaluation Orchestrator (Cache -> Local Rules -> Compact AI)."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Optional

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
from poe2_overlay.core.item_taxonomy import (
    can_apply_quality,
    is_weapon_class,
    map_item_class_to_slot,
    max_rune_sockets,
    recommend_best_rune,
)
from poe2_overlay.core import local_rules as _local_rules
from poe2_overlay.core.local_rules import (
    evaluate_locally,
    get_progression_stage,
    pick_disposal_verdict,
)
from poe2_overlay.core.models import EvalResult, ItemRarity, ParsedItem, Verdict
from poe2_overlay.core.stat_extractor import extract_item_stats
from poe2_overlay.sync.gear_manager import GearManager

logger = logging.getLogger("poe2_overlay.evaluator")


def _reconcile_ai_badge(verdict: Verdict, old_badge: Optional[str]) -> Optional[str]:
    """Strip provisional '?' markers and align comparison badge prefix with the final AI verdict."""
    if not old_badge:
        return old_badge
    # Extract parenthetical detail if present (e.g. '(-14% vs Behemoth Crown)')
    paren_idx = old_badge.find("(")
    suffix = f" {old_badge[paren_idx:]}" if paren_idx != -1 else ""
    prefix_map = {
        Verdict.EQUIP: "AI UPGRADE",
        Verdict.SIDEGRADE: "SIDEGRADE",
        Verdict.TRADE: "TRADE",
        Verdict.CRAFT: "CRAFT",
        Verdict.SALVAGE: "DOWNGRADE",
        Verdict.DISENCHANT: "DOWNGRADE",
        Verdict.SELL: "DOWNGRADE",
    }
    if any(old_badge.startswith(p) for p in ("UPGRADE?", "DOWNGRADE?", "SIDEGRADE", "UPGRADE ", "DOWNGRADE ")):
        new_prefix = prefix_map.get(verdict, old_badge.split(" ", 1)[0].rstrip("?"))
        return f"{new_prefix}{suffix}".strip()
    return old_badge.replace("?", "")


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
        purged = self.cache.purge_stale_versions(_local_rules.RULES_VERSION)
        if purged > 0:
            logger.info(
                "Purged %d stale cache entries from previous rules versions (active: %s)",
                purged,
                _local_rules.RULES_VERSION,
            )
        self._provider_override = provider_override
        self._cached_provider: Optional[AIProvider] = None
        self._cached_provider_key: Optional[tuple[str, str, str, float]] = None

        self.session_tokens_used: int = 0
        self.session_ai_calls: int = 0
        self.session_zero_token_hits: int = 0

    def update_config(self, new_config: AppConfig) -> None:
        self.config = new_config
        self._cached_provider = None
        self._cached_provider_key = None

    def _get_profile_hash(self) -> str:
        base = (
            self.gear_manager.profile.profile_hash
            if (self.gear_manager.profile and self.gear_manager.profile.profile_hash)
            else "no_profile"
        )
        return f"{_local_rules.RULES_VERSION}:{base}"

    def _build_provider(self) -> Optional[AIProvider]:
        if self._provider_override is not None:
            return self._provider_override

        ai_cfg = self.config.ai
        if ai_cfg.provider == "gemini":
            key = get_gemini_api_key()
            if not key:
                return None
            cache_key = ("gemini", ai_cfg.model, key, ai_cfg.timeout_seconds)
            if self._cached_provider is not None and self._cached_provider_key == cache_key:
                return self._cached_provider
            self._cached_provider = GeminiProvider(
                api_key=key,
                model=ai_cfg.model,
                timeout_seconds=ai_cfg.timeout_seconds,
            )
            self._cached_provider_key = cache_key
            return self._cached_provider
        if ai_cfg.provider == "openai":
            key = os.environ.get("OPENAI_API_KEY", "").strip()
            if not key:
                return None
            cache_key = ("openai", ai_cfg.model, key, ai_cfg.timeout_seconds)
            if self._cached_provider is not None and self._cached_provider_key == cache_key:
                return self._cached_provider
            self._cached_provider = OpenAICompatProvider(
                base_url="https://api.openai.com/v1",
                model=ai_cfg.model,
                api_key=key,
                provider_name="openai",
                timeout_seconds=ai_cfg.timeout_seconds,
            )
            self._cached_provider_key = cache_key
            return self._cached_provider
        if ai_cfg.provider == "ollama":
            cache_key = ("ollama", ai_cfg.model, ai_cfg.ollama_base_url, ai_cfg.timeout_seconds)
            if self._cached_provider is not None and self._cached_provider_key == cache_key:
                return self._cached_provider
            self._cached_provider = OpenAICompatProvider(
                base_url=ai_cfg.ollama_base_url,
                model=ai_cfg.model,
                api_key="",
                provider_name="ollama",
                timeout_seconds=ai_cfg.timeout_seconds,
            )
            self._cached_provider_key = cache_key
            return self._cached_provider
        return None

    def evaluate_fast(self, item: ParsedItem) -> FastEvalOutcome:
        """Run Tier 0 (Cache) and Tier 1 (Local Rules) synchronously (<1ms, 0 tokens)."""
        profile_hash = self._get_profile_hash()

        # Tier 0: SQLite Cache (bypass if an equipped PoB2 item is being enriched with live DPS/defenses)
        cached = self.cache.get(item.item_hash, profile_hash)
        if cached is not None:
            needs_enrichment = False
            if cached.verdict == Verdict.EQUIPPED:
                for eq in self.gear_manager.gear.slots.values():
                    if (
                        eq.item.name == item.name
                        and eq.item.base_type == item.base_type
                        and (
                            (eq.item.weapon is None and item.weapon is not None)
                            or (eq.item.defenses is None and item.defenses is not None)
                        )
                    ):
                        needs_enrichment = True
                        break
            if not needs_enrichment:
                self.session_zero_token_hits += 1
                return FastEvalOutcome(result=cached, needs_ai=False)

        # Tier 1: Deterministic Local Rules
        decision = evaluate_locally(
            item=item,
            profile=self.gear_manager.profile,
            gear=self.gear_manager.gear,
            blueprint=self.gear_manager.blueprint,
        )

        # Auto-enrich PoB2-imported equipped gear with live in-game DPS / defenses when hovered with F5!
        if decision.result.verdict == Verdict.EQUIPPED and decision.target_slot:
            eq_slot = self.gear_manager.gear.slots.get(decision.target_slot)
            if eq_slot is not None and (
                (eq_slot.item.weapon is None and item.weapon is not None)
                or (eq_slot.item.defenses is None and item.defenses is not None)
            ):
                self.gear_manager.equip_item(item, slot_override=decision.target_slot)
                profile_hash = self._get_profile_hash()
                dps_str = (
                    f" ({item.weapon.total_dps:.1f} DPS)"
                    if item.weapon and item.weapon.total_dps > 0
                    else ""
                )
                logger.info(
                    "Auto-enriched PoB2 %s '%s' with live in-game stats%s",
                    decision.target_slot,
                    item.display_title,
                    dps_str,
                )
                decision.result.summary = (
                    f"Synced live in-game stats for your equipped {decision.target_slot}{dps_str}! "
                    "Future weapon comparisons will now use exact DPS."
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
            result.vs_equip_pct = fallback_result.vs_equip_pct
            result.vs_build_pct = fallback_result.vs_build_pct
            result.build_fit_reasons = list(fallback_result.build_fit_reasons)
            # Hard guard: when target_slot is None (incompatible weapon/off-hand class), AI may ONLY
            # decide TRADE (for other players) vs vendor/salvage — NEVER EQUIP / CRAFT / SIDEGRADE!
            if target_slot is None and result.verdict in (
                Verdict.EQUIP,
                Verdict.CRAFT,
                Verdict.SIDEGRADE,
            ):
                result.verdict = Verdict.TRADE if result.trade_hint else Verdict.SELL
                if result.verdict == Verdict.SELL:
                    result.summary = (
                        f"Incompatible class ({item.item_class}) for your build."
                    )

            # Post-AI resistance & Boots Movement Speed safety nets:
            cand_stats = extract_item_stats(item) if target_slot else None
            if result.verdict == Verdict.EQUIP and equipped is not None and cand_stats is not None:
                uncapped_ele_loss = 0
                for elem, cv, ev in (
                    ("fire", cand_stats.fire_res, equipped.stats.fire_res),
                    ("cold", cand_stats.cold_res, equipped.stats.cold_res),
                    ("lightning", cand_stats.lightning_res, equipped.stats.lightning_res),
                ):
                    cap = profile.res_caps.get(elem, 75)
                    cur = profile.res_totals.get(elem, 0)
                    if cv < ev and (cur < cap or (cur - ev + cv) < cap):
                        uncapped_ele_loss += ev - cv
                if uncapped_ele_loss >= 35:
                    result.verdict = Verdict.SIDEGRADE
                    result.summary = (
                        f"Caution: loses -{uncapped_ele_loss}% total elemental resistances while uncapped. "
                        f"{result.summary}"
                    ).strip()

            # In late campaign / endgame (lvl >= 35), Boots with 0% MS (or losing >= 10% MS vs >= 20% equipped)
            # must NEVER be rated EQUIP or SIDEGRADE — route to disposal (DISENCHANT/SALVAGE/SELL).
            if (
                target_slot == "Boots"
                and profile.character.level >= 35
                and item.rarity != ItemRarity.UNIQUE
                and result.verdict in (Verdict.EQUIP, Verdict.SIDEGRADE)
                and cand_stats is not None
            ):
                eq_ms = equipped.stats.movement_speed if equipped is not None else 0
                if cand_stats.movement_speed == 0 or (
                    eq_ms >= 20 and (eq_ms - cand_stats.movement_speed) >= 10
                ):
                    result.verdict = Verdict.SELL
                    result.trade_hint = None
                    result.summary = (
                        f"Boots with {cand_stats.movement_speed}% Movement Speed are not viable at level "
                        f"{profile.character.level} (equipped: {eq_ms}% MS)."
                    )

            # Guardrail: Bejewelled items CANNOT add Rune sockets or socket Runes
            if item.is_bejewelled and result.verdict == Verdict.CRAFT:
                blob = f"{result.summary} {result.trade_hint or ''}".lower()
                if any(k in blob for k in ("artificer", "socket", "rune")):
                    result.verdict = Verdict.SIDEGRADE
                    result.trade_hint = None
                    result.summary = (
                        "Bejewelled item cannot have Rune sockets added with Artificer's Orb "
                        "or socket Runes — evaluate on its existing mods only."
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

            result.comparison_badge = _reconcile_ai_badge(result.verdict, result.comparison_badge)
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
            fb_verdict = fallback_result.verdict
            fb_summary = f"AI unavailable ({type(exc).__name__}). Local estimate: {fallback_result.summary}"
            # On AI outage (e.g. 503), do not keep a 0-Life Rare as SIDEGRADE if it loses >= 45 Life for marginal res
            if (
                fb_verdict == Verdict.SIDEGRADE
                and item.rarity == ItemRarity.RARE
                and equipped is not None
                and not fallback_result.trade_hint
            ):
                cs = extract_item_stats(item)
                life_delta = cs.max_life - equipped.stats.max_life
                res_delta = (
                    (cs.fire_res - equipped.stats.fire_res)
                    + (cs.cold_res - equipped.stats.cold_res)
                    + (cs.lightning_res - equipped.stats.lightning_res)
                    + (cs.chaos_res - equipped.stats.chaos_res)
                )
                if cs.max_life == 0 and life_delta <= -45 and res_delta < 35:
                    stage = get_progression_stage(profile.character.level)
                    fb_verdict, disp_note = pick_disposal_verdict(item, stage)
                    fb_summary = (
                        f"AI unavailable ({type(exc).__name__}). Loses {abs(life_delta)} Life (0 Life) "
                        f"for marginal resistances. {disp_note}"
                    )
            return EvalResult(
                verdict=fb_verdict,
                comparison_badge=fallback_result.comparison_badge,
                stat_deltas=fallback_result.stat_deltas,
                summary=fb_summary,
                trade_hint=fallback_result.trade_hint,
                source="local",
                score=fallback_result.score,
                tokens_used=0,
            )

    def _build_craft_state(self, item: ParsedItem, slot_name: Optional[str]) -> dict[str, Any]:
        """Compute deterministic PoE 2 crafting state (open affixes, sockets, quality, best rune)."""
        max_sockets = 0 if item.is_bejewelled else max_rune_sockets(item.item_class)
        can_quality = can_apply_quality(item.item_class)
        explicit_count = len(item.explicit_mods)
        max_mods = 2 if item.rarity == ItemRarity.MAGIC else (6 if item.rarity == ItemRarity.RARE else 0)
        open_affixes = max(0, max_mods - explicit_count)
        known_p = sum(1 for m in item.mods if m.affix_kind == "P")
        known_s = sum(1 for m in item.mods if m.affix_kind == "S")

        profile = self.gear_manager.profile
        best_rune = (
            ""
            if item.is_bejewelled
            else recommend_best_rune(item.item_class, profile.res_gaps if profile else None)
        )

        state: dict[str, Any] = {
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
        if item.is_bejewelled:
            state["bejewelled"] = True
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
            # Post-AI guardrail: Bejewelled items CANNOT receive Artificer's Orb sockets or Runes
            if item.is_bejewelled:
                craft_blob = f"{ai_resp.action} {result.summary} {result.trade_hint or ''}".lower()
                if ai_resp.action == "SOCKET / RUNE" or any(
                    k in craft_blob for k in ("artificer", "socket", "rune")
                ):
                    slot_tag = f" ({slot_name})" if slot_name else ""
                    result.verdict = Verdict.INFO
                    result.comparison_badge = f"CRAFT ADVICE{slot_tag}: DO NOT INVEST"
                    if bool(state.get("can_qual")):
                        qual_orb = (
                            "Blacksmith's Whetstone"
                            if is_weapon_class(item.item_class)
                            else "Armourer's Scrap"
                        )
                        result.trade_hint = f"Quality only ({qual_orb}) or replace soon"
                        result.summary = (
                            "Bejewelled item cannot have Rune sockets added with Artificer's Orb or socket Runes. "
                            f"Do not invest crafting orbs — only cheap {qual_orb} if needed, or replace soon."
                        )
                    else:
                        result.trade_hint = "Save currency / replace item"
                        result.summary = (
                            "Bejewelled item cannot have Rune sockets added with Artificer's Orb or socket Runes. "
                            "Save your currency for a stronger upgrade."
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
