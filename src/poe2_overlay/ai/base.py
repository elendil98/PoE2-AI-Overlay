"""Abstract AI provider interface and structured JSON response schema."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Literal, Optional

from pydantic import BaseModel

from poe2_overlay.core.models import EvalResult, Verdict


class AIEvalPayloadResponse(BaseModel):
    v: Literal["EQUIP", "CRAFT", "SIDEGRADE", "TRADE", "SELL"]
    s: str
    trade: Optional[str] = None


class AICraftPayloadResponse(BaseModel):
    action: Literal["SAFE CRAFT", "SOCKET / RUNE", "RISKY CHAOS", "DO NOT INVEST"]
    s: str
    next_step: Optional[str] = None


class AIJudgeResponse(BaseModel):
    agrees_with_tool: bool
    expected_verdict: str
    severity: Literal["none", "minor", "major"]
    disagreement_reason: str
    suspected_root_cause: str


def ai_craft_to_eval_result(
    parsed: AICraftPayloadResponse,
    provider_name: str,
    tokens_used: int,
    slot_name: Optional[str] = None,
) -> EvalResult:
    verdict = Verdict.CRAFT if parsed.action in ("SAFE CRAFT", "SOCKET / RUNE") else Verdict.SIDEGRADE
    if parsed.action == "DO NOT INVEST":
        verdict = Verdict.INFO
    slot_tag = f" ({slot_name})" if slot_name else ""
    return EvalResult(
        verdict=verdict,
        comparison_badge=f"CRAFT ADVICE{slot_tag}: {parsed.action}",
        summary=parsed.s.strip(),
        trade_hint=parsed.next_step.strip() if parsed.next_step else None,
        source=f"ai:{provider_name}",
        tokens_used=tokens_used,
    )


def ai_response_to_eval_result(
    parsed: AIEvalPayloadResponse,
    provider_name: str,
    tokens_used: int,
    score: Optional[float] = None,
    comparison_badge: Optional[str] = None,
    stat_deltas: Optional[list[str]] = None,
) -> EvalResult:
    verdict_map = {
        "EQUIP": Verdict.EQUIP,
        "CRAFT": Verdict.CRAFT,
        "SIDEGRADE": Verdict.SIDEGRADE,
        "TRADE": Verdict.TRADE,
        "SELL": Verdict.SELL,
    }
    return EvalResult(
        verdict=verdict_map[parsed.v],
        summary=parsed.s.strip(),
        comparison_badge=comparison_badge,
        stat_deltas=stat_deltas or [],
        trade_hint=parsed.trade.strip() if parsed.trade else None,
        source=f"ai:{provider_name}",
        score=score,
        tokens_used=tokens_used,
    )


class AIProvider(ABC):
    name: str = "ai"

    @abstractmethod
    def evaluate_item(self, system_prompt: str, user_payload_json: str) -> tuple[AIEvalPayloadResponse, int]:
        """Evaluate an item payload and return (structured_response, total_tokens_used)."""

    def advise_craft(
        self, system_prompt: str, user_payload_json: str
    ) -> tuple[AICraftPayloadResponse, int]:
        """Advise PoE 2 crafting steps (Augment/Regal/Exalt/Chaos/Rune/Quality) on an equipped item."""
        raise NotImplementedError(f"Craft advice is not implemented for provider '{self.name}'.")
