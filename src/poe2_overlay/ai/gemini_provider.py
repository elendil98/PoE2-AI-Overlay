"""Google Gemini Tier 2 AI provider using google-genai Structured Output with strict timeout & 503 fallback."""

from __future__ import annotations

import json
import logging
import time

from google import genai
from google.genai import types

from poe2_overlay.ai.base import (
    AICraftPayloadResponse,
    AIEvalPayloadResponse,
    AIProvider,
)

logger = logging.getLogger("poe2_overlay.ai.gemini")


class GeminiProvider(AIProvider):
    name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        timeout_seconds: float = 12.0,
    ) -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is not configured.")
        # Google Gemini API enforces a minimum manual HTTP deadline of 10s (10000ms)
        self._timeout_ms = max(12000, int(timeout_seconds * 1000))
        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=self._timeout_ms,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        self._model = model

    def evaluate_item(
        self, system_prompt: str, user_payload_json: str
    ) -> tuple[AIEvalPayloadResponse, int]:
        models_to_try = [self._model]
        if self._model == "gemini-3.5-flash-lite":
            models_to_try.append("gemini-3.5-flash")

        last_exc: Exception | None = None
        for idx, m_name in enumerate(models_to_try):
            t0 = time.monotonic()
            try:
                logger.info(
                    "Tier 2 AI request -> %s (timeout %.1fs)",
                    m_name,
                    self._timeout_ms / 1000.0,
                )
                response = self._client.models.generate_content(
                    model=m_name,
                    contents=user_payload_json,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        response_mime_type="application/json",
                        response_schema=AIEvalPayloadResponse,
                        thinking_config=types.ThinkingConfig(thinking_level="MINIMAL"),
                        temperature=0.15,
                        max_output_tokens=160,
                    ),
                )
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                raw_text = (response.text or "").strip()
                data = json.loads(raw_text)
                parsed = AIEvalPayloadResponse.model_validate(data)

                tokens = 0
                usage = getattr(response, "usage_metadata", None)
                if usage is not None:
                    tokens = int(getattr(usage, "total_token_count", 0) or 0)
                logger.info(
                    "Tier 2 AI done (%s) in %dms -> %s (%d tokens)",
                    m_name,
                    elapsed_ms,
                    parsed.v,
                    tokens,
                )
                return parsed, tokens
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                last_exc = exc
                err_txt = str(exc)
                if idx == 0 and len(models_to_try) > 1 and ("503" in err_txt or "UNAVAILABLE" in err_txt):
                    logger.warning(
                        "%s returned 503 after %dms — falling back to %s",
                        m_name,
                        elapsed_ms,
                        models_to_try[1],
                    )
                    continue
                logger.warning("Tier 2 AI error (%s, %dms): %s", m_name, elapsed_ms, exc)
                raise

        raise last_exc or RuntimeError("Gemini evaluation failed.")

    def advise_craft(
        self, system_prompt: str, user_payload_json: str
    ) -> tuple[AICraftPayloadResponse, int]:
        models_to_try = [self._model]
        if self._model == "gemini-3.5-flash-lite":
            models_to_try.append("gemini-3.5-flash")

        last_exc: Exception | None = None
        for idx, m_name in enumerate(models_to_try):
            t0 = time.monotonic()
            try:
                logger.info(
                    "Craft Advice AI request -> %s (timeout %.1fs)",
                    m_name,
                    self._timeout_ms / 1000.0,
                )
                response = self._client.models.generate_content(
                    model=m_name,
                    contents=user_payload_json,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        response_mime_type="application/json",
                        response_schema=AICraftPayloadResponse,
                        thinking_config=types.ThinkingConfig(thinking_level="MINIMAL"),
                        temperature=0.15,
                        max_output_tokens=180,
                    ),
                )
                raw_text = (response.text or "").strip()
                parsed = AICraftPayloadResponse.model_validate(json.loads(raw_text))
                usage = getattr(response, "usage_metadata", None)
                tokens = int(getattr(usage, "total_token_count", 0) or 0)
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                logger.info(
                    "Craft Advice AI done (%s) in %dms -> %s (%d tokens)",
                    m_name,
                    elapsed_ms,
                    parsed.action,
                    tokens,
                )
                return parsed, tokens
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                last_exc = exc
                err_txt = str(exc)
                if idx == 0 and len(models_to_try) > 1 and ("503" in err_txt or "UNAVAILABLE" in err_txt):
                    logger.warning(
                        "%s returned 503 after %dms — falling back to %s",
                        m_name,
                        elapsed_ms,
                        models_to_try[1],
                    )
                    continue
                logger.warning("Craft Advice AI error (%s, %dms): %s", m_name, elapsed_ms, exc)
                raise

        raise last_exc or RuntimeError("Gemini craft advice failed.")
