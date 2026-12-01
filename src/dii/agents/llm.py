"""Model access shared by every architecture: live Claude API, or replay of recorded responses.

Every response is handled as a plain dict (`BetaMessage.to_dict()`), so a live run, a replayed run
and a scripted test run go through exactly the same loop. Budgets (tokens and dollars) are enforced
here, per run, across every call of every agent in that run.
"""

from __future__ import annotations

from dataclasses import dataclass, field

DEFAULT_MODEL = "claude-opus-5-5"

# USD per million tokens: (input, output, cache read). Cache writes (5-min TTL) bill 1.25x input.
# Anthropic first-party prices, cached 2026-11-03; check before publishing cost results.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}


class BudgetExhausted(Exception):
    pass


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cost_usd: float = 0.0
    unpriced_calls: int = 0
    calls: int = 0
    models: list[str] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        return (self.input_tokens + self.output_tokens
                + self.cache_read_input_tokens + self.cache_creation_input_tokens)

    def add(self, response: dict) -> None:
        u = response.get("usage") or {}
        inp, out = u.get("input_tokens") or 0, u.get("output_tokens") or 0
        cr, cw = u.get("cache_read_input_tokens") or 0, u.get("cache_creation_input_tokens") or 0
        self.input_tokens += inp
        self.output_tokens += out
        self.cache_read_input_tokens += cr
        self.cache_creation_input_tokens += cw
        self.calls += 1
        model = response.get("model", "")
        if model not in self.models:
            self.models.append(model)
        price = PRICES.get(model)
        if price is None:
            self.unpriced_calls += 1
            return
        p_in, p_out, p_read = price
        self.cost_usd += (inp * p_in + out * p_out + cr * p_read + cw * p_in * 1.25) / 1_000_000

    def to_json(self) -> dict:
        return {
            "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "total_tokens": self.total_tokens, "cost_usd": round(self.cost_usd, 6),
            "unpriced_calls": self.unpriced_calls, "calls": self.calls, "models": self.models,
        }


@dataclass
class Budget:
    """Hard per-run limits, shared by all agents of one run (orchestrator included)."""

    max_total_tokens: int = 150_000
    max_cost_usd: float = 1.00
    usage: Usage = field(default_factory=Usage)

    def check(self) -> None:
        if self.usage.total_tokens >= self.max_total_tokens:
            raise BudgetExhausted(f"token budget {self.max_total_tokens} used ({self.usage.total_tokens})")
        if self.usage.cost_usd >= self.max_cost_usd:
            raise BudgetExhausted(f"cost budget ${self.max_cost_usd:.2f} used (${self.usage.cost_usd:.4f})")


class LiveLLM:
    """Claude via the Messages API. Credentials come from the environment (ANTHROPIC_API_KEY)."""

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "high", max_tokens: int = 16000,
                 fallbacks: bool = True):
        import anthropic

        self.client = anthropic.Anthropic()
        self.model, self.effort, self.max_tokens, self.fallbacks = model, effort, max_tokens, fallbacks

    def describe(self) -> dict:
        return {"mode": "live", "model": self.model, "effort": self.effort, "max_tokens": self.max_tokens,
                "fallbacks": "default" if self.fallbacks else None}

    def create(self, system: str, tools: list[dict], messages: list[dict]) -> dict:
        kwargs = {}
        if self.fallbacks:
            # On a safety decline the API reruns the request on a fallback model; usage.iterations shows it.
            kwargs = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=self.max_tokens,
            system=system,
            tools=tools,
            messages=messages,
            output_config={"effort": self.effort},
            cache_control={"type": "ephemeral"},  # the loop resends a growing prefix every turn
            **kwargs,
        )
        return response.to_dict()


class ReplayLLM:
    """Returns recorded (or scripted) responses in order. Needs no API key and costs nothing."""

    def __init__(self, responses: list[dict], label: str = "replay"):
        self.responses = list(responses)
        self.label = label
        self.i = 0

    def describe(self) -> dict:
        model = self.responses[0].get("model") if self.responses else None
        return {"mode": self.label, "model": model, "responses": len(self.responses)}

    def create(self, system: str, tools: list[dict], messages: list[dict]) -> dict:
        if self.i >= len(self.responses):
            raise RuntimeError(f"{self.label}: no recorded response #{self.i + 1}")
        response = self.responses[self.i]
        self.i += 1
        return response
