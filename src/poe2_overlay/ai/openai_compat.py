"""OpenAI-compatible Tier 2 AI provider (works with OpenAI API and local Ollama)."""

from __future__ import annotations

import json

import httpx

from poe2_overlay.ai.base import AIEvalPayloadResponse, AIProvider


class OpenAICompatProvider(AIProvider):
    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        provider_name: str = "openai",
        timeout_seconds: float = 8.0,
    ) -> None:
        self.name = provider_name
        self._endpoint = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._api_key = api_key
        self._timeout = timeout_seconds

    def evaluate_item(
        self, system_prompt: str, user_payload_json: str
    ) -> tuple[AIEvalPayloadResponse, int]:
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        body = {
            "model": self._model,
            "temperature": 0.15,
            "max_tokens": 180,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_payload_json},
            ],
        }

        resp = httpx.post(
            self._endpoint,
            headers=headers,
            json=body,
            timeout=self._timeout,
        )
        resp.raise_for_status()
        payload = resp.json()
        content = payload["choices"][0]["message"]["content"]
        parsed = AIEvalPayloadResponse.model_validate(json.loads(content))
        tokens = int(payload.get("usage", {}).get("total_tokens", 0) or 0)
        return parsed, tokens
