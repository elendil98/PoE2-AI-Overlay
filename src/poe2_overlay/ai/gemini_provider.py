"""Google Gemini Tier 2 AI provider using google-genai Structured Output with strict timeout & 503 fallback."""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Optional, TypeVar

from google import genai
from google.genai import types
from pydantic import BaseModel

from poe2_overlay.ai.base import (
    AICraftPayloadResponse,
    AIEvalPayloadResponse,
    AIJudgeResponse,
    AIProvider,
)
from poe2_overlay.config import GEMINI_MODELS_CACHE_PATH
from poe2_overlay.core.io_utils import atomic_write_text

logger = logging.getLogger("poe2_overlay.ai.gemini")

_T = TypeVar("_T", bound=BaseModel)

FALLBACK_GEMINI_MODELS: list[str] = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
    "gemini-3.5-pro",
]

_EXCLUDED_MODEL_SUBSTRINGS: tuple[str, ...] = (
    "embedding",
    "imagen",
    "veo",
    "tts",
    "aqa",
    "robotics",
    "audio",
    "live",
    "computer-use",
    "deep-research",
    "nano-banana",
    "-image",
    "preview-image",
    "omni",
)

# Models still listed by models.list() that return 404 NOT_FOUND for newer API keys
_DEPRECATED_MODEL_IDS: frozenset[str] = frozenset({
    "gemini-2.5-pro",
    "gemini-2.5-flash",
    "gemini-2.5-flash-lite",
})

_RE_GEMINI_VER = re.compile(r"gemini-(\d+(?:\.\d+)?)")


def _parse_version_num(model_id: str) -> float:
    m = _RE_GEMINI_VER.search(model_id.lower())
    if not m:
        return 0.0
    try:
        return float(m.group(1))
    except ValueError:
        return 0.0


def _is_preview_or_exp(model_id: str) -> bool:
    low = model_id.lower()
    return any(tag in low for tag in ("preview", "exp", "latest"))


def rank_models_for_primary(models: list[str]) -> list[str]:
    """Order Gemini models for fast F5 evaluation: newest flash-lite / flash first, then pro."""
    def _key(m: str) -> tuple[int, float, int, str]:
        low = m.lower()
        tier = 0 if "flash-lite" in low else (1 if "flash" in low else 2)
        ver = _parse_version_num(low)
        exp_pen = 1 if _is_preview_or_exp(low) else 0
        return (tier, -ver, exp_pen, low)

    return sorted(dict.fromkeys(models), key=_key)


def rank_models_for_judge(models: list[str]) -> list[str]:
    """Order Gemini models for LLM-as-a-Judge: newest pro / full reasoning models first, non-lite preferred."""
    def _key(m: str) -> tuple[int, float, int, str]:
        low = m.lower()
        tier = 0 if "pro" in low else (1 if ("flash" in low and "lite" not in low) else 2)
        ver = _parse_version_num(low)
        exp_pen = 1 if _is_preview_or_exp(low) else 0
        return (tier, -ver, exp_pen, low)

    return sorted(dict.fromkeys(models), key=_key)


def pick_best_replacement(
    current_model: str,
    available: list[str],
    *,
    for_judge: bool = False,
) -> Optional[str]:
    """Return current_model if available, otherwise the highest-ranked compatible substitute."""
    if not available:
        return None
    if current_model in available:
        return current_model
    ranked = rank_models_for_judge(available) if for_judge else rank_models_for_primary(available)
    return ranked[0] if ranked else available[0]


def load_cached_gemini_models(cache_path: Path = GEMINI_MODELS_CACHE_PATH) -> list[str]:
    """Load the last discovered Gemini model list from disk (offline fallback)."""
    if not cache_path.exists():
        return list(FALLBACK_GEMINI_MODELS)
    try:
        raw = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            cleaned = [str(x).strip() for x in raw if str(x).strip()]
            if cleaned:
                return cleaned
    except Exception as exc:
        logger.debug("Failed loading cached Gemini models from %s: %s", cache_path, exc)
    return list(FALLBACK_GEMINI_MODELS)


def save_cached_gemini_models(
    models: list[str],
    cache_path: Path = GEMINI_MODELS_CACHE_PATH,
) -> None:
    """Persist discovered Gemini models atomically to disk for offline fallback."""
    if not models:
        return
    try:
        atomic_write_text(cache_path, json.dumps(models, indent=2))
    except OSError as exc:
        logger.debug("Failed saving Gemini models cache %s: %s", cache_path, exc)


def _is_eligible_gemini_model(model_id: str, supported_actions: Optional[list[str]]) -> bool:
    low = model_id.lower()
    if not low.startswith("gemini-"):
        return False
    if low in _DEPRECATED_MODEL_IDS:
        return False
    if any(bad in low for bad in _EXCLUDED_MODEL_SUBSTRINGS):
        return False
    if supported_actions is not None and len(supported_actions) > 0:
        if not any(str(act).lower() == "generatecontent" for act in supported_actions):
            return False
    return True


def fetch_available_gemini_models(
    api_key: str,
    *,
    timeout_seconds: float = 5.0,
    cache_path: Path = GEMINI_MODELS_CACHE_PATH,
    client: Any = None,
) -> tuple[list[str], bool]:
    """Query Gemini API (client.models.list()) for available generateContent models.

    Returns (models_sorted_newest_first, from_api). Falls back to disk cache if offline or on error.
    """
    if not api_key and client is None:
        return load_cached_gemini_models(cache_path), False

    try:
        if client is None:
            timeout_ms = max(5000, int(timeout_seconds * 1000))
            client = genai.Client(
                api_key=api_key,
                http_options=types.HttpOptions(
                    timeout=timeout_ms,
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            )
        discovered: list[str] = []
        for m in client.models.list():
            raw_name = str(getattr(m, "name", "") or "").strip()
            model_id = raw_name.removeprefix("models/")
            actions = getattr(m, "supported_actions", None)
            if _is_eligible_gemini_model(model_id, actions):
                discovered.append(model_id)

        # Deduplicate and sort newest version first
        unique = list(dict.fromkeys(discovered))
        unique.sort(key=lambda mid: (-_parse_version_num(mid), 1 if _is_preview_or_exp(mid) else 0, mid.lower()))

        if unique:
            save_cached_gemini_models(unique, cache_path=cache_path)
            logger.info("Discovered %d available Gemini models from API", len(unique))
            return unique, True
        logger.warning("Gemini models.list() returned 0 eligible models — using cached fallback")
    except Exception as exc:
        logger.warning("Gemini model discovery failed (%s: %s) — using cached fallback", type(exc).__name__, exc)

    return load_cached_gemini_models(cache_path), False


def create_gemini_client(api_key: str, timeout_seconds: float = 12.0) -> genai.Client:
    """Create a hardened google-genai Client (minimum 12s deadline, single attempt to avoid 60s stalls)."""
    timeout_ms = max(12000, int(timeout_seconds * 1000))
    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=timeout_ms,
            retry_options=types.HttpRetryOptions(attempts=1),
        ),
    )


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
        self._timeout_ms = max(12000, int(timeout_seconds * 1000))
        self._client = create_gemini_client(api_key=api_key, timeout_seconds=timeout_seconds)
        self._model = model

    def _generate_structured(
        self,
        label: str,
        system_prompt: str,
        user_payload_json: str,
        schema: type[_T],
        max_output_tokens: int,
    ) -> tuple[_T, int]:
        models_to_try = [self._model]
        if self._model == "gemini-3.5-flash-lite":
            models_to_try.append("gemini-3.5-flash")

        last_exc: Exception | None = None
        for idx, m_name in enumerate(models_to_try):
            t0 = time.monotonic()
            try:
                logger.info(
                    "%s AI request -> %s (timeout %.1fs)",
                    label,
                    m_name,
                    self._timeout_ms / 1000.0,
                )
                response = self._client.models.generate_content(
                    model=m_name,
                    contents=user_payload_json,
                    config=types.GenerateContentConfig(
                        system_instruction=system_prompt,
                        response_mime_type="application/json",
                        response_schema=schema,
                        thinking_config=types.ThinkingConfig(
                            thinking_level=types.ThinkingLevel.MINIMAL
                        ),
                        temperature=0.15,
                        max_output_tokens=max_output_tokens,
                    ),
                )
                raw_text = (response.text or "").strip()
                parsed = schema.model_validate(json.loads(raw_text))
                usage = getattr(response, "usage_metadata", None)
                tokens = int(getattr(usage, "total_token_count", 0) or 0)
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                logger.info(
                    "%s AI done (%s) in %dms (%d tokens)",
                    label,
                    m_name,
                    elapsed_ms,
                    tokens,
                )
                return parsed, tokens
            except Exception as exc:
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                last_exc = exc
                err_txt = str(exc)
                if idx == 0 and len(models_to_try) > 1 and ("503" in err_txt or "UNAVAILABLE" in err_txt.upper()):
                    logger.warning(
                        "%s returned 503 after %dms — falling back to %s",
                        m_name,
                        elapsed_ms,
                        models_to_try[1],
                    )
                    continue
                logger.warning("%s AI error (%s, %dms): %s", label, m_name, elapsed_ms, exc)
                raise

        raise last_exc or RuntimeError(f"Gemini {label} failed.")

    def evaluate_item(
        self, system_prompt: str, user_payload_json: str
    ) -> tuple[AIEvalPayloadResponse, int]:
        return self._generate_structured(
            label="Tier 2",
            system_prompt=system_prompt,
            user_payload_json=user_payload_json,
            schema=AIEvalPayloadResponse,
            max_output_tokens=160,
        )

    def advise_craft(
        self, system_prompt: str, user_payload_json: str
    ) -> tuple[AICraftPayloadResponse, int]:
        return self._generate_structured(
            label="Craft Advice",
            system_prompt=system_prompt,
            user_payload_json=user_payload_json,
            schema=AICraftPayloadResponse,
            max_output_tokens=180,
        )


def run_gemini_judge(
    api_key: str,
    model: str,
    system_prompt: str,
    user_payload_json: str,
    timeout_seconds: float = 60.0,
    client: Any = None,
) -> tuple[AIJudgeResponse, int]:
    """Run an isolated background LLM-as-a-Judge call with bounded thinking to avoid 504 timeouts."""
    if not api_key and client is None:
        raise ValueError("GEMINI_API_KEY is not configured.")
    if client is None:
        client = create_gemini_client(api_key=api_key, timeout_seconds=timeout_seconds)
    logger.info("AI Judge request -> %s (timeout %.1fs)", model, timeout_seconds)

    low = model.lower()
    thinking_cfg: Optional[types.ThinkingConfig] = (
        types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL)
        if ("gemini-3" in low or "gemini-4" in low)
        else (types.ThinkingConfig(thinking_budget=1024) if "gemini-2.5" in low else None)
    )

    try:
        response = client.models.generate_content(
            model=model,
            contents=user_payload_json,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                response_mime_type="application/json",
                response_schema=AIJudgeResponse,
                thinking_config=thinking_cfg,
                temperature=0.1,
                max_output_tokens=2048,
            ),
        )
    except Exception as exc:
        err_txt = str(exc).upper()
        if thinking_cfg is not None and (
            "400" in err_txt or "INVALID_ARGUMENT" in err_txt or "THINKING" in err_txt
        ):
            response = client.models.generate_content(
                model=model,
                contents=user_payload_json,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    response_mime_type="application/json",
                    response_schema=AIJudgeResponse,
                    temperature=0.1,
                    max_output_tokens=2048,
                ),
            )
        else:
            raise

    raw_text = (response.text or "").strip()
    if not raw_text:
        raise ValueError(f"Empty response from Judge model '{model}'.")
    parsed = AIJudgeResponse.model_validate(json.loads(raw_text))
    usage = getattr(response, "usage_metadata", None)
    tokens = int(getattr(usage, "total_token_count", 0) or 0)
    return parsed, tokens


def _classify_api_error(exc: Exception) -> str:
    txt = str(exc)
    upper = txt.upper()
    if "404" in txt or "NOT_FOUND" in upper:
        return "404 NOT_FOUND — switch model"
    if "403" in txt or "PERMISSION_DENIED" in upper or "API_KEY" in upper:
        return "403 FORBIDDEN — check API key"
    if "429" in txt or "RESOURCE_EXHAUSTED" in upper:
        return "429 RATE LIMIT"
    if "503" in txt or "UNAVAILABLE" in upper:
        return "503 UNAVAILABLE"
    if "TIMEOUT" in upper or "DEADLINE" in upper:
        return "Timeout"
    return f"{type(exc).__name__}"


def ping_gemini_model(
    api_key: str,
    model: str,
    *,
    timeout_seconds: float = 20.0,
    client: Any = None,
) -> tuple[bool, int, str]:
    """Send a minimal fast ping (minimal thinking) to verify a Gemini model responds on this API key.

    Returns (ok, elapsed_ms, detail_or_error).
    """
    if not api_key and client is None:
        return False, 0, "Missing API key"
    t0 = time.monotonic()
    try:
        if client is None:
            client = create_gemini_client(api_key=api_key, timeout_seconds=timeout_seconds)

        low = model.lower()
        thinking_cfg: Optional[types.ThinkingConfig] = (
            types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL)
            if "gemini-3" in low
            else types.ThinkingConfig(thinking_budget=0)
        )

        try:
            client.models.generate_content(
                model=model,
                contents="OK",
                config=types.GenerateContentConfig(
                    temperature=0.0,
                    max_output_tokens=16,
                    thinking_config=thinking_cfg,
                ),
            )
        except Exception as exc:
            # Safe fallback for models that reject thinking_budget=0 / thinking_level=MINIMAL with 400
            err_txt = str(exc).upper()
            if "400" in err_txt or "INVALID_ARGUMENT" in err_txt or "THINKING" in err_txt:
                client.models.generate_content(
                    model=model,
                    contents="OK",
                    config=types.GenerateContentConfig(
                        temperature=0.0,
                        max_output_tokens=16,
                    ),
                )
            else:
                raise

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return True, elapsed_ms, "OK"
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        code = _classify_api_error(exc)
        logger.warning("Gemini ping failed (%s, %dms): %s", model, elapsed_ms, exc)
        return False, elapsed_ms, code
