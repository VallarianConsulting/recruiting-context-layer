"""OpenRouter chat-completions client with structured output. The API key is read from the environment
and never logged or included in an error message."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from .config import ExtractionConfig, api_key


@dataclass(frozen=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(self.prompt_tokens + other.prompt_tokens,
                     self.completion_tokens + other.completion_tokens,
                     self.cost_usd + other.cost_usd)


@dataclass(frozen=True)
class LLMResponse:
    text: str
    usage: Usage


class LLMClient(Protocol):
    def complete(self, system: str, user: str, schema: dict) -> LLMResponse: ...


class OpenRouterClient:
    def __init__(self, config: ExtractionConfig, key: str | None = None) -> None:
        self._config = config
        self._key = key or api_key()

    def complete(self, system: str, user: str, schema: dict) -> LLMResponse:
        import httpx  # imported here so the pure modules need no HTTP dependency

        cfg = self._config
        body = {
            "model": cfg.model,
            "temperature": cfg.temperature,
            "max_tokens": cfg.max_output_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "extraction", "strict": True, "schema": schema},
            },
            "usage": {"include": True},
        }
        resp = httpx.post(
            f"{cfg.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self._key}"},
            json=body,
            timeout=cfg.timeout_s,
        )
        if resp.status_code >= 400:
            # Body only: the request (which carries the key header) is never echoed.
            raise RuntimeError(f"OpenRouter HTTP {resp.status_code}: {resp.text[:300]}")
        data = resp.json()
        usage = data.get("usage") or {}
        pt, ct = int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
        cost = usage.get("cost")
        if cost is None:
            cost = pt * cfg.prompt_price + ct * cfg.completion_price
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            text = ""
        return LLMResponse(text=text, usage=Usage(pt, ct, float(cost)))
