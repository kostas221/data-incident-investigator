"""Model access shared by every architecture, for more than one provider.

Three layers, so a live run, a replayed run and a scripted test run share one loop:
  - a *format* keeps the conversation in the provider's own message shape and turns each raw
    response into a provider-neutral `Turn` (text, tool calls, stop reason, usage);
  - an *LLM* sends a request and returns the raw response as a dict (live API, or a recording);
  - a `Budget` enforces per-run token and dollar limits across every call of every agent in a run.

Supported providers: "openai" (Responses API), "openai-chat" (Chat Completions) and "anthropic"
(Messages API). Reasoning models such as gpt-6-luna accept function tools with reasoning only on
the Responses API.
For a fair architecture comparison, keep one provider and one model for the whole evaluation.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import random
import threading
import time
from dataclasses import dataclass, field
from decimal import Decimal

DEFAULT_MODELS = {"anthropic": "claude-opus-5-5", "openai": None, "openai-chat": None}  # openai: pass --model

# USD per million tokens: (input, output, cached input). Anthropic cache writes bill 1.25x input.
# Anthropic first-party prices, cached 2026-11-03. OpenAI prices are not built in: pass them per run.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}


class BudgetExhausted(Exception):
    pass


# -- provider-neutral turn --------------------------------------------------------------------------


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict
    input_error: str | None = None  # the model sent arguments that are not a JSON object


@dataclass
class Turn:
    model: str
    stop: str  # tool_use | end_turn | max_tokens | refusal | api_error
    text: str
    tool_calls: list[ToolCall]
    usage: dict  # input, output, cache_read, cache_write (input excludes cached tokens)
    stop_detail: str | None = None


@dataclass
class ToolResult:
    id: str
    content: str
    is_error: bool = False

    def to_json(self) -> dict:
        return {"id": self.id, "content": self.content, "is_error": self.is_error}


# -- formats ------------------------------------------------------------------------------------------


class AnthropicFormat:
    provider = "anthropic"

    def __init__(self, system: str, tools: list[dict]):
        self.system, self.tools, self.messages = system, tools, []

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def request(self) -> dict:
        return {"system": self.system, "tools": self.tools, "messages": self.messages}

    @staticmethod
    def parse(raw: dict) -> Turn:
        content = raw.get("content") or []
        u = raw.get("usage") or {}
        stop = raw.get("stop_reason") or "end_turn"
        return Turn(
            model=raw.get("model", ""),
            stop=stop if stop in ("tool_use", "max_tokens", "refusal") else "end_turn",
            text="".join(b.get("text", "") for b in content if b.get("type") == "text"),
            tool_calls=[ToolCall(b["id"], b["name"], b.get("input") or {})
                        for b in content if b.get("type") == "tool_use"],
            usage={"input": u.get("input_tokens") or 0, "output": u.get("output_tokens") or 0,
                   "cache_read": u.get("cache_read_input_tokens") or 0,
                   "cache_write": u.get("cache_creation_input_tokens") or 0},
            stop_detail=json.dumps(raw.get("stop_details")) if raw.get("stop_details") else None,
        )

    def add_assistant(self, raw: dict) -> None:
        # Content goes back unchanged, thinking blocks included.
        self.messages.append({"role": "assistant", "content": raw.get("content") or []})

    def add_tool_results(self, results: list[ToolResult]) -> None:
        blocks = []
        for r in results:
            block: dict[str, object] = {"type": "tool_result", "tool_use_id": r.id, "content": r.content}
            if r.is_error:
                block["is_error"] = True
            blocks.append(block)
        self.messages.append({"role": "user", "content": blocks})


class OpenAIChatFormat:
    """OpenAI Chat Completions."""

    provider = "openai-chat"

    def __init__(self, system: str, tools: list[dict]):
        self.messages: list[dict] = [{"role": "system", "content": system}]
        self.tools = [
            {"type": "function",
             "function": {"name": t["name"], "description": t["description"], "parameters": t["input_schema"]}}
            for t in tools
        ]

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})

    def request(self) -> dict:
        return {"messages": self.messages, "tools": self.tools}

    @staticmethod
    def parse(raw: dict) -> Turn:
        choice = (raw.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            try:
                args = json.loads(fn.get("arguments") or "{}")
                error = None if isinstance(args, dict) else "arguments are not a JSON object"
            except json.JSONDecodeError as e:
                args, error = {}, f"arguments are not valid JSON: {e}"
            calls.append(ToolCall(tc["id"], fn.get("name", ""), args if isinstance(args, dict) else {}, error))
        finish = choice.get("finish_reason")
        if msg.get("refusal") or finish == "content_filter":
            stop = "refusal"
        elif finish == "length":
            stop = "max_tokens"
        elif calls:
            stop = "tool_use"
        else:
            stop = "end_turn"
        u = raw.get("usage") or {}
        prompt = u.get("prompt_tokens") or 0
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        return Turn(
            model=raw.get("model", ""), stop=stop, text=msg.get("content") or "", tool_calls=calls,
            usage={"input": prompt - cached, "output": u.get("completion_tokens") or 0,
                   "cache_read": cached, "cache_write": 0},
            stop_detail=msg.get("refusal"),
        )

    def add_assistant(self, raw: dict) -> None:
        msg = ((raw.get("choices") or [{}])[0]).get("message") or {}
        out = {"role": "assistant", "content": msg.get("content")}
        if msg.get("tool_calls"):
            out["tool_calls"] = [
                {"id": tc["id"], "type": "function",
                 "function": {"name": tc["function"]["name"], "arguments": tc["function"]["arguments"]}}
                for tc in msg["tool_calls"]
            ]
        self.messages.append(out)

    def add_tool_results(self, results: list[ToolResult]) -> None:
        # Chat Completions has no is_error flag: the error is stated in the content.
        for r in results:
            self.messages.append({"role": "tool", "tool_call_id": r.id,
                                  "content": ("ERROR: " + r.content) if r.is_error else r.content})


class OpenAIResponsesFormat:
    """OpenAI Responses API. Output items (reasoning, messages, function calls) go back as input."""

    provider = "openai"

    def __init__(self, system: str, tools: list[dict]):
        self.instructions = system
        self.input: list[dict] = []
        self.tools = [
            {"type": "function", "name": t["name"], "description": t["description"], "parameters": t["input_schema"]}
            for t in tools
        ]

    def add_user(self, text: str) -> None:
        self.input.append({"role": "user", "content": text})

    def request(self) -> dict:
        return {"instructions": self.instructions, "tools": self.tools, "input": self.input}

    @staticmethod
    def parse(raw: dict) -> Turn:
        calls, texts, refusal = [], [], None
        for item in raw.get("output") or []:
            kind = item.get("type")
            if kind == "function_call":
                try:
                    args = json.loads(item.get("arguments") or "{}")
                    error = None if isinstance(args, dict) else "arguments are not a JSON object"
                except json.JSONDecodeError as e:
                    args, error = {}, f"arguments are not valid JSON: {e}"
                calls.append(ToolCall(item["call_id"], item.get("name", ""),
                                      args if isinstance(args, dict) else {}, error))
            elif kind == "message":
                for part in item.get("content") or []:
                    if part.get("type") == "output_text":
                        texts.append(part.get("text", ""))
                    elif part.get("type") == "refusal":
                        refusal = part.get("refusal", "")
        reason = (raw.get("incomplete_details") or {}).get("reason")
        error_obj = raw.get("error")
        if refusal is not None or reason == "content_filter":
            stop = "refusal"
            detail = refusal or reason
        elif raw.get("status") == "failed" or error_obj:
            stop = "api_error"
            detail = json.dumps(error_obj, ensure_ascii=False) if error_obj else "response failed"
        elif raw.get("status") == "incomplete" and not calls:
            stop = "max_tokens"
            detail = reason
        elif calls:
            stop = "tool_use"
            detail = reason
        else:
            stop = "end_turn"
            detail = reason
        u = raw.get("usage") or {}
        total_in = u.get("input_tokens") or 0
        details = u.get("input_tokens_details") or {}
        cached = details.get("cached_tokens") or 0
        written = details.get("cache_write_tokens") or 0
        # Both are reported as breakdowns of input_tokens; count every token once.
        return Turn(
            model=raw.get("model", ""), stop=stop, text="".join(texts), tool_calls=calls,
            usage={"input": max(total_in - cached - written, 0), "output": u.get("output_tokens") or 0,
                   "cache_read": cached, "cache_write": written},
            stop_detail=detail,
        )

    def add_assistant(self, raw: dict) -> None:
        self.input.extend(raw.get("output") or [])

    def add_tool_results(self, results: list[ToolResult]) -> None:
        for r in results:
            self.input.append({"type": "function_call_output", "call_id": r.id,
                               "output": ("ERROR: " + r.content) if r.is_error else r.content})


OpenAIFormat = OpenAIChatFormat  # earlier name

FORMATS = {"anthropic": AnthropicFormat, "openai": OpenAIResponsesFormat, "openai-chat": OpenAIChatFormat}


# -- usage, prices, budget ---------------------------------------------------------------------------


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    _cost_decimal: Decimal = field(default_factory=lambda: Decimal("0"), repr=False)
    unpriced_calls: int = 0
    calls: int = 0
    models: list[str] = field(default_factory=list)
    prices: dict | None = None  # {"input": .., "output": .., "cached": ..} per MTok, overrides PRICES

    @property
    def cost_usd(self) -> float:
        return float(self._cost_decimal)

    @cost_usd.setter
    def cost_usd(self, value: float) -> None:
        self._cost_decimal = Decimal(str(value))

    @property
    def total_tokens(self) -> int:
        return (self.input_tokens + self.output_tokens
                + self.cache_read_input_tokens + self.cache_creation_input_tokens)

    def add(self, turn: Turn) -> None:
        u = turn.usage
        self.input_tokens += u["input"]
        self.output_tokens += u["output"]
        self.cache_read_input_tokens += u["cache_read"]
        self.cache_creation_input_tokens += u["cache_write"]
        self.calls += 1
        if turn.model not in self.models:
            self.models.append(turn.model)
        if self.prices:
            p_in, p_out, p_read = self.prices["input"], self.prices["output"], self.prices["cached"]
            p_write = self.prices.get("cache_write", p_in)
        elif turn.model in PRICES:
            p_in, p_out, p_read = PRICES[turn.model]
            p_write = p_in * 1.25  # Anthropic 5-minute cache writes
        else:
            self.unpriced_calls += 1
            return
        turn_cost = (
            Decimal(u["input"]) * Decimal(str(p_in))
            + Decimal(u["output"]) * Decimal(str(p_out))
            + Decimal(u["cache_read"]) * Decimal(str(p_read))
            + Decimal(u["cache_write"]) * Decimal(str(p_write))
        ) / Decimal("1000000")
        self._cost_decimal += turn_cost

    def to_json(self) -> dict:
        return {
            "input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "total_tokens": self.total_tokens, "cost_usd": round(float(self._cost_decimal), 6),
            "unpriced_calls": self.unpriced_calls, "calls": self.calls, "models": self.models,
            "prices_per_mtok": self.prices,
        }


@dataclass
class Budget:
    """Hard per-run limits, shared by all agents of one run (orchestrator included)."""

    max_total_tokens: int = 150_000
    max_cost_usd: float = 1.00
    usage: Usage = field(default_factory=Usage)
    reserve_per_call_tokens: int = 0
    reserve_per_call_usd: float = 0.0
    enforce_request_reservation: bool = False
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)
    _reserved_tokens: int = field(default=0, init=False, repr=False, compare=False)
    _reserved_cost: Decimal = field(default_factory=lambda: Decimal("0"), init=False, repr=False, compare=False)

    def _pricing_for(self, model: str) -> tuple[Decimal, Decimal] | None:
        if self.usage.prices:
            return Decimal(str(self.usage.prices["input"])), Decimal(str(self.usage.prices["output"]))
        if model in PRICES:
            p_in, p_out, _ = PRICES[model]
            return Decimal(str(p_in)), Decimal(str(p_out))
        return None

    def reserve_for_request(
        self,
        request: dict,
        *,
        model: str = "",
        max_output_tokens: int = 0,
    ) -> tuple[tuple[int, Decimal], int]:
        """Conservatively estimate input+output tokens & worst-case USD before calling an LLM.

        Caps `max_output_tokens` to fit the remaining token and cost budget so concurrent calls
        cannot race past `max_total_tokens` or `max_cost_usd`.
        """
        serialized = json.dumps(request, ensure_ascii=False, default=str)
        est_in = max(1, len(serialized) // 4)
        pricing = self._pricing_for(model)
        max_cost = Decimal(str(self.max_cost_usd))
        with self._lock:
            cur_tok = self.usage.total_tokens + self._reserved_tokens
            cur_cost = self.usage._cost_decimal + self._reserved_cost
            rem_tok = self.max_total_tokens - cur_tok
            if rem_tok <= 0 or est_in > rem_tok:
                raise BudgetExhausted(f"token budget {self.max_total_tokens} used ({cur_tok} + {est_in} est input)")
            rem_out_by_tok = max(0, rem_tok - est_in)
            capped_out = min(max(int(max_output_tokens), 0), rem_out_by_tok) if max_output_tokens > 0 else rem_out_by_tok

            est_cost = Decimal("0")
            if pricing is not None:
                p_in, p_out = pricing
                in_cost = (Decimal(est_in) * p_in) / Decimal("1000000")
                rem_cost = max_cost - cur_cost
                if rem_cost <= 0 or in_cost > rem_cost:
                    raise BudgetExhausted(
                        f"cost budget ${self.max_cost_usd:.2f} used (${float(cur_cost):.4f} + ${float(in_cost):.4f} est)"
                    )
                if p_out > 0:
                    max_out_by_cost = int(((rem_cost - in_cost) * Decimal("1000000")) // p_out)
                    capped_out = min(capped_out, max(0, max_out_by_cost))
                est_cost = in_cost + (Decimal(capped_out) * p_out) / Decimal("1000000")
            elif cur_cost >= max_cost:
                raise BudgetExhausted(f"cost budget ${self.max_cost_usd:.2f} used (${float(cur_cost):.4f})")

            est_tok = est_in + capped_out
            self._reserved_tokens += est_tok
            self._reserved_cost += est_cost
            return (est_tok, est_cost), capped_out

    def check(self) -> None:
        with self._lock:
            eff_tokens = self.usage.total_tokens + self._reserved_tokens
            eff_cost = self.usage._cost_decimal + self._reserved_cost
            if eff_tokens >= self.max_total_tokens:
                raise BudgetExhausted(f"token budget {self.max_total_tokens} used ({eff_tokens})")
            if eff_cost >= Decimal(str(self.max_cost_usd)):
                raise BudgetExhausted(f"cost budget ${self.max_cost_usd:.2f} used (${float(eff_cost):.4f})")

    def reserve(
        self,
        estimated_tokens: int | None = None,
        estimated_cost_usd: float | None = None,
    ) -> tuple[int, Decimal]:
        """Atomically reserve budget before an in-flight LLM call to prevent parallel overspend races."""
        est_tok = self.reserve_per_call_tokens if estimated_tokens is None else max(int(estimated_tokens), 0)
        est_cost = Decimal(str(self.reserve_per_call_usd if estimated_cost_usd is None else max(float(estimated_cost_usd), 0.0)))
        max_cost = Decimal(str(self.max_cost_usd))
        with self._lock:
            cur_tok = self.usage.total_tokens + self._reserved_tokens
            cur_cost = self.usage._cost_decimal + self._reserved_cost
            if cur_tok >= self.max_total_tokens or (est_tok > 0 and cur_tok + est_tok > self.max_total_tokens):
                raise BudgetExhausted(f"token budget {self.max_total_tokens} used ({cur_tok} + {est_tok} est)")
            if cur_cost >= max_cost or (est_cost > 0 and cur_cost + est_cost > max_cost):
                raise BudgetExhausted(
                    f"cost budget ${self.max_cost_usd:.2f} used (${float(cur_cost):.4f} + ${float(est_cost):.4f} est)"
                )
            self._reserved_tokens += est_tok
            self._reserved_cost += est_cost
            return est_tok, est_cost

    def release(self, reservation: tuple[int, Decimal] | None) -> None:
        """Release an unused reservation (e.g. on API error, timeout, or cancellation)."""
        if reservation is None:
            return
        est_tok, est_cost = reservation
        with self._lock:
            self._reserved_tokens = max(0, self._reserved_tokens - est_tok)
            self._reserved_cost = max(Decimal("0"), self._reserved_cost - est_cost)

    def settle(self, turn: Turn, reservation: tuple[int, Decimal] | None = None) -> None:
        """Atomically release a reservation and record the completed turn's actual usage."""
        with self._lock:
            if reservation is not None:
                est_tok, est_cost = reservation
                self._reserved_tokens = max(0, self._reserved_tokens - est_tok)
                self._reserved_cost = max(Decimal("0"), self._reserved_cost - est_cost)
            self.usage.add(turn)

    def record(self, turn: Turn) -> None:
        with self._lock:
            self.usage.add(turn)


# -- retry helper for transient provider failures ----------------------------------------------------

_RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504, 529}


def _is_retryable(exc: BaseException) -> bool:
    status = getattr(exc, "status_code", None)
    if status in _RETRYABLE_STATUS:
        return True
    name = type(exc).__name__
    return any(k in name for k in ("RateLimit", "Timeout", "Connection", "Overloaded", "InternalServer"))


def _retry_delay(attempt: int, base: float = 0.5, cap: float = 8.0) -> float:
    return min(cap, base * (2 ** attempt)) * (0.5 + random.random() * 0.5)


def _call_with_retry(fn, api_errors: tuple, max_retries: int = 3):
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except api_errors as exc:
            if attempt >= max_retries or not _is_retryable(exc):
                raise
            time.sleep(_retry_delay(attempt))


async def _acall_with_retry(fn, api_errors: tuple, max_retries: int = 3):
    for attempt in range(max_retries + 1):
        try:
            return await fn()
        except api_errors as exc:
            if attempt >= max_retries or not _is_retryable(exc):
                raise
            await asyncio.sleep(_retry_delay(attempt))


# -- LLM clients: request in, raw response dict out ---------------------------------------------------


class LiveAnthropicLLM:
    """Claude via the Messages API. Credentials from the environment (ANTHROPIC_API_KEY)."""

    provider = "anthropic"

    def __init__(self, model: str, effort: str = "high", max_tokens: int = 16000, fallbacks: bool = True,
                 timeout: float = 60.0, max_retries: int = 3):
        import anthropic

        self.client = anthropic.Anthropic(timeout=timeout, max_retries=0)
        self.model, self.effort, self.max_tokens, self.fallbacks = model, effort, max_tokens, fallbacks
        self.timeout, self.max_retries = timeout, max_retries
        self.api_errors = (anthropic.APIError,)

    def describe(self) -> dict:
        return {"provider": self.provider, "mode": "live", "model": self.model, "effort": self.effort,
                "max_tokens": self.max_tokens, "fallbacks": "default" if self.fallbacks else None}

    def create(self, request: dict, *, max_output_tokens: int | None = None) -> dict:
        kwargs = {}
        if self.fallbacks:
            # On a safety decline the API reruns the request on a fallback model.
            kwargs = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        eff_max = self.max_tokens if max_output_tokens is None else max(1, min(self.max_tokens, int(max_output_tokens)))
        response = _call_with_retry(
            lambda: self.client.beta.messages.create(
                model=self.model, max_tokens=eff_max, output_config={"effort": self.effort},
                cache_control={"type": "ephemeral"}, **request, **kwargs,
            ),
            self.api_errors,
            self.max_retries,
        )
        return response.to_dict()

    async def acreate(self, request: dict, *, max_output_tokens: int | None = None) -> dict:
        """Async variant: cancelling it (worker timeout) cancels the HTTP request."""
        import anthropic

        loop = asyncio.get_running_loop()
        if getattr(self, "_aloop", None) is not loop:
            self._aclient = anthropic.AsyncAnthropic(timeout=self.timeout, max_retries=0)
            self._aloop = loop
        kwargs = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"} if self.fallbacks else {}
        eff_max = self.max_tokens if max_output_tokens is None else max(1, min(self.max_tokens, int(max_output_tokens)))
        response = await _acall_with_retry(
            lambda: self._aclient.beta.messages.create(
                model=self.model, max_tokens=eff_max, output_config={"effort": self.effort},
                cache_control={"type": "ephemeral"}, **request, **kwargs,
            ),
            self.api_errors,
            self.max_retries,
        )
        return response.to_dict()

    async def aclose(self) -> None:
        aclient = getattr(self, "_aclient", None)
        if aclient is not None:
            aloop = getattr(self, "_aloop", None)
            try:
                cur_loop = asyncio.get_running_loop()
            except RuntimeError:
                cur_loop = None
            if aloop is None or cur_loop is aloop:
                await aclient.close()
            self._aclient = None
            self._aloop = None

    @asynccontextmanager
    async def session(self):
        try:
            yield self
        finally:
            await self.aclose()


class LiveOpenAILLM:
    """OpenAI via the Responses API (default) or Chat Completions. Credentials: OPENAI_API_KEY."""

    def __init__(self, model: str, api: str = "responses", max_output_tokens: int = 16000,
                 reasoning_effort: str | None = None, store: bool = False,
                 timeout: float = 60.0, max_retries: int = 3):
        import openai

        if api not in ("responses", "chat"):
            raise ValueError("api must be 'responses' or 'chat'")
        self.client = openai.OpenAI(timeout=timeout, max_retries=0)
        self.provider = "openai" if api == "responses" else "openai-chat"
        self.model, self.api = model, api
        self.max_output_tokens, self.reasoning_effort = max_output_tokens, reasoning_effort
        self.store, self.timeout, self.max_retries = store, timeout, max_retries
        self.api_errors = (openai.APIError,)

    def describe(self) -> dict:
        return {"provider": self.provider, "mode": "live", "model": self.model, "api": self.api,
                "max_output_tokens": self.max_output_tokens, "reasoning_effort": self.reasoning_effort,
                "store": self.store if self.api == "responses" else None}

    def create(self, request: dict, *, max_output_tokens: int | None = None) -> dict:
        eff_max = (
            self.max_output_tokens
            if max_output_tokens is None
            else max(1, min(self.max_output_tokens, int(max_output_tokens)))
        )
        if self.api == "responses":
            kwargs = {"store": self.store}
            if self.reasoning_effort:
                kwargs["reasoning"] = {"effort": self.reasoning_effort}
            response = _call_with_retry(
                lambda: self.client.responses.create(
                    model=self.model, max_output_tokens=eff_max, **request, **kwargs),
                self.api_errors,
                self.max_retries,
            )
        else:
            kwargs = {"reasoning_effort": self.reasoning_effort} if self.reasoning_effort else {}
            response = _call_with_retry(
                lambda: self.client.chat.completions.create(
                    model=self.model, max_completion_tokens=eff_max, **request, **kwargs),
                self.api_errors,
                self.max_retries,
            )
        return response.model_dump(mode="json", exclude_none=True)

    async def acreate(self, request: dict, *, max_output_tokens: int | None = None) -> dict:
        """Async variant: cancelling it (worker timeout) cancels the HTTP request."""
        import openai

        eff_max = (
            self.max_output_tokens
            if max_output_tokens is None
            else max(1, min(self.max_output_tokens, int(max_output_tokens)))
        )
        loop = asyncio.get_running_loop()
        if getattr(self, "_aloop", None) is not loop:
            self._aclient = openai.AsyncOpenAI(timeout=self.timeout, max_retries=0)
            self._aloop = loop
        if self.api == "responses":
            kwargs = {"store": self.store}
            if self.reasoning_effort:
                kwargs["reasoning"] = {"effort": self.reasoning_effort}
            response = await _acall_with_retry(
                lambda: self._aclient.responses.create(
                    model=self.model, max_output_tokens=eff_max, **request, **kwargs),
                self.api_errors,
                self.max_retries,
            )
        else:
            kwargs = {"reasoning_effort": self.reasoning_effort} if self.reasoning_effort else {}
            response = await _acall_with_retry(
                lambda: self._aclient.chat.completions.create(
                    model=self.model, max_completion_tokens=eff_max, **request, **kwargs),
                self.api_errors,
                self.max_retries,
            )
        return response.model_dump(mode="json", exclude_none=True)

    async def aclose(self) -> None:
        aclient = getattr(self, "_aclient", None)
        if aclient is not None:
            aloop = getattr(self, "_aloop", None)
            try:
                cur_loop = asyncio.get_running_loop()
            except RuntimeError:
                cur_loop = None
            if aloop is None or cur_loop is aloop:
                await aclient.close()
            self._aclient = None
            self._aloop = None

    @asynccontextmanager
    async def session(self):
        try:
            yield self
        finally:
            await self.aclose()


class ReplayLLM:
    """Returns recorded (or scripted) raw responses in order. No API key, no cost."""

    api_errors: tuple = ()

    def __init__(self, responses: list[dict], provider: str = "openai", label: str = "replay"):
        if provider not in FORMATS:
            raise ValueError(f"unknown provider {provider}")
        self.responses, self.provider, self.label, self.i = list(responses), provider, label, 0

    def describe(self) -> dict:
        model = self.responses[0].get("model") if self.responses else None
        return {"provider": self.provider, "mode": self.label, "model": model, "responses": len(self.responses)}

    def create(self, request: dict) -> dict:
        if self.i >= len(self.responses):
            raise RuntimeError(f"{self.label}: no recorded response #{self.i + 1}")
        self.i += 1
        response = self.responses[self.i - 1]
        return {k: v for k, v in response.items() if k != "_delay_s"}

    async def acreate(self, request: dict) -> dict:
        """A scripted response may carry `_delay_s` to simulate a slow model (timeout tests)."""
        if self.i < len(self.responses) and self.responses[self.i].get("_delay_s"):
            await asyncio.sleep(self.responses[self.i]["_delay_s"])
        return self.create(request)
