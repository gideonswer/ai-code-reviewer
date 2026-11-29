"""Model providers.

Both providers are called over plain HTTPS with ``httpx`` and both have free
tiers that only need an API key:

* Google Gemini  - https://aistudio.google.com/apikey
* Groq           - https://console.groq.com/keys

Providers are tried in the order given by ``LLM_PROVIDER_ORDER``; if one is
rate limited or down, the next one takes the request.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Protocol

import httpx

from .config import Settings

log = logging.getLogger(__name__)


class ProviderError(RuntimeError):
    pass


@dataclass
class Completion:
    data: dict
    provider: str
    model: str


class Provider(Protocol):
    name: str
    model: str

    async def complete_json(self, system: str, user: str) -> dict: ...


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str, model: str, timeout: float) -> None:
        self.api_key, self.model, self.timeout = api_key, model, timeout

    async def complete_json(self, system: str, user: str) -> dict:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            r = await client.post(url, json=payload, headers={"x-goog-api-key": self.api_key})
        if r.status_code != 200:
            raise ProviderError(f"gemini returned {r.status_code}: {r.text[:300]}")
        try:
            parts = r.json()["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts)
        except (KeyError, IndexError) as exc:
            raise ProviderError(f"gemini returned no content: {r.text[:300]}") from exc
        return parse_json_object(text)


class GroqProvider:
    name = "groq"

    def __init__(self, api_key: str, model: str, timeout: float) -> None:
        self.api_key, self.model, self.timeout = api_key, model, timeout

    async def complete_json(self, system: str, user: str) -> dict:
        payload = {
            "model": self.model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            r = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                json=payload,
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
        if r.status_code != 200:
            raise ProviderError(f"groq returned {r.status_code}: {r.text[:300]}")
        try:
            text = r.json()["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as exc:
            raise ProviderError(f"groq returned no content: {r.text[:300]}") from exc
        return parse_json_object(text)


def build_providers(settings: Settings) -> list[Provider]:
    available: dict[str, Provider] = {}
    if settings.gemini_api_key:
        available["gemini"] = GeminiProvider(
            settings.gemini_api_key, settings.gemini_model, settings.llm_timeout_seconds
        )
    if settings.groq_api_key:
        available["groq"] = GroqProvider(settings.groq_api_key, settings.groq_model, settings.llm_timeout_seconds)
    return [available[name] for name in settings.providers if name in available]


class ModelRouter:
    """Tries each configured provider in turn until one returns valid JSON."""

    def __init__(self, providers: list[Provider]) -> None:
        self.providers = providers

    @property
    def enabled(self) -> bool:
        return bool(self.providers)

    async def complete_json(self, system: str, user: str) -> Completion:
        errors: list[str] = []
        for provider in self.providers:
            try:
                data = await provider.complete_json(system, user)
                return Completion(data=data, provider=provider.name, model=provider.model)
            except (ProviderError, httpx.HTTPError, ValueError) as exc:
                log.warning("provider %s failed: %s", provider.name, exc)
                errors.append(f"{provider.name}: {exc}")
        raise ProviderError("; ".join(errors) or "no model provider is configured")


def parse_json_object(text: str) -> dict:
    """Parse a JSON object, tolerating code fences or leading prose."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.S)
    if fenced:
        text = fenced.group(1)
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        start, end = text.find("{"), text.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("model response did not contain a JSON object") from exc
        data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("model response was not a JSON object")
    return data
