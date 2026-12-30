"""Atomic token & cost reservation ledger for 2026 frontier/reasoning models (Section 05 / PR 06).

Handles 2026 billing realities:
- Pre-call atomic reservation of input + max_output + max_reasoning tokens.
- Separate pricing for cached_input_tokens vs uncached_input_tokens (Prompt Caching).
- Uncertain billing quarantine: TIMEOUT or transport drop without usage receipt
  keeps the reserved amount quarantined instead of silently releasing budget!
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass


class BudgetExceededError(RuntimeError):
    """Raised when a call cannot reserve sufficient token/cost budget or deadline expired."""


@dataclass(frozen=True)
class ModelPricing:
    """Exact integer micro-USD ($1e-6) per 1,000,000 tokens to avoid float drift."""

    model_id: str
    input_micro_usd_per_1m: int
    cached_input_micro_usd_per_1m: int
    output_micro_usd_per_1m: int
    reasoning_micro_usd_per_1m: int

    def estimate_max_micro_usd(
        self,
        *,
        estimated_input_tokens: int,
        max_output_tokens: int,
        max_reasoning_tokens: int = 0,
    ) -> int:
        # Conservative pre-call reservation assumes 0% cache hit on input.
        in_cost = (estimated_input_tokens * self.input_micro_usd_per_1m + 999_999) // 1_000_000
        out_cost = (max_output_tokens * self.output_micro_usd_per_1m + 999_999) // 1_000_000
        reas_cost = (max_reasoning_tokens * self.reasoning_micro_usd_per_1m + 999_999) // 1_000_000
        return in_cost + out_cost + reas_cost

    def compute_actual_micro_usd(
        self,
        *,
        uncached_input_tokens: int,
        cached_input_tokens: int,
        output_tokens: int,
        reasoning_tokens: int = 0,
    ) -> int:
        in_cost = (uncached_input_tokens * self.input_micro_usd_per_1m + 999_999) // 1_000_000
        cache_cost = (cached_input_tokens * self.cached_input_micro_usd_per_1m + 999_999) // 1_000_000
        out_cost = (output_tokens * self.output_micro_usd_per_1m + 999_999) // 1_000_000
        reas_cost = (reasoning_tokens * self.reasoning_micro_usd_per_1m + 999_999) // 1_000_000
        return in_cost + cache_cost + out_cost + reas_cost


@dataclass(frozen=True)
class TokenReservationRequest:
    reservation_id: str
    role: str
    estimated_input_tokens: int
    max_output_tokens: int
    max_reasoning_tokens: int = 0


@dataclass
class _ActiveReservation:
    request: TokenReservationRequest
    reserved_tokens: int
    reserved_micro_usd: int
    state: str = "reserved"  # "reserved" | "settled" | "settled_with_overage" | "settled_late" | "uncertain_quarantined" | "cancelled_pre_send"
    actual_micro_usd: int = 0
    actual_tokens: int = 0
    reasoning_overflow: bool = False
    overage_tokens: int = 0
    overage_micro_usd: int = 0


_SETTLED_STATES = frozenset({"settled", "settled_with_overage", "settled_late"})
_COMMITTED_UNSETTLED_STATES = frozenset({"reserved", "uncertain_quarantined"})


class ReservationLedger:
    """Thread-safe shared budget ledger across parallel LangGraph workers."""

    def __init__(
        self,
        *,
        pricing: ModelPricing | None,
        max_total_micro_usd: int,
        max_total_tokens: int,
        deadline_monotonic: float | None = None,
        live_mode: bool = False,
    ) -> None:
        if live_mode and pricing is None:
            raise ValueError("Unknown model pricing blocks live_mode execution.")
        self._pricing = pricing
        self._max_micro_usd = max_total_micro_usd
        self._max_tokens = max_total_tokens
        self._deadline = deadline_monotonic
        self._lock = threading.Lock()
        self._entries: dict[str, _ActiveReservation] = {}
        self._cancelled = False

    def cancel_run(self) -> None:
        with self._lock:
            self._cancelled = True

    def reserve(self, req: TokenReservationRequest) -> int:
        """Atomically reserve tokens & cost prior to dispatching an LLM call."""
        if req.estimated_input_tokens < 0 or req.max_output_tokens <= 0 or req.max_reasoning_tokens < 0:
            raise ValueError("Invalid token bounds in reservation request.")

        with self._lock:
            if self._cancelled:
                raise BudgetExceededError("Run has been cancelled.")
            if self._deadline is not None and time.monotonic() >= self._deadline:
                raise BudgetExceededError("Shared run deadline expired before dispatch.")
            if req.reservation_id in self._entries:
                raise ValueError(f"Duplicate reservation_id: {req.reservation_id}")

            req_tokens = (
                req.estimated_input_tokens + req.max_output_tokens + req.max_reasoning_tokens
            )
            req_micro_usd = (
                self._pricing.estimate_max_micro_usd(
                    estimated_input_tokens=req.estimated_input_tokens,
                    max_output_tokens=req.max_output_tokens,
                    max_reasoning_tokens=req.max_reasoning_tokens,
                )
                if self._pricing is not None
                else 0
            )

            committed_tokens = self._committed_tokens_unlocked()
            committed_usd = self._committed_micro_usd_unlocked()

            if committed_tokens + req_tokens > self._max_tokens:
                raise BudgetExceededError(
                    f"Token budget exceeded: {committed_tokens + req_tokens} > {self._max_tokens}"
                )
            if committed_usd + req_micro_usd > self._max_micro_usd:
                raise BudgetExceededError(
                    f"Cost budget exceeded: {committed_usd + req_micro_usd} > {self._max_micro_usd} micro-USD"
                )

            self._entries[req.reservation_id] = _ActiveReservation(
                request=req,
                reserved_tokens=req_tokens,
                reserved_micro_usd=req_micro_usd,
            )
            return req_micro_usd

    def settle_success(
        self,
        reservation_id: str,
        *,
        uncached_input_tokens: int,
        cached_input_tokens: int = 0,
        output_tokens: int,
        reasoning_tokens: int = 0,
        late: bool = False,
    ) -> int:
        """Settle actual provider usage after receiving a verified response.

        Always commits actual billed usage (even on reasoning/output overflow or late arrival
        after cancellation) so the ledger never hides spend.
        """
        for label, count in (
            ("uncached_input_tokens", uncached_input_tokens),
            ("cached_input_tokens", cached_input_tokens),
            ("output_tokens", output_tokens),
            ("reasoning_tokens", reasoning_tokens),
        ):
            if type(count) is not int or count < 0:
                raise ValueError(f"{label} must be a non-negative integer, got {count!r}")

        with self._lock:
            entry = self._entries[reservation_id]
            if entry.state != "reserved":
                raise RuntimeError(f"Cannot settle reservation in state {entry.state}")
            actual_tokens = (
                uncached_input_tokens + cached_input_tokens + output_tokens + reasoning_tokens
            )
            actual_usd = (
                self._pricing.compute_actual_micro_usd(
                    uncached_input_tokens=uncached_input_tokens,
                    cached_input_tokens=cached_input_tokens,
                    output_tokens=output_tokens,
                    reasoning_tokens=reasoning_tokens,
                )
                if self._pricing is not None
                else 0
            )
            req = entry.request
            reasoning_overflow = reasoning_tokens > req.max_reasoning_tokens
            token_overage = max(0, actual_tokens - entry.reserved_tokens)
            usd_overage = max(0, actual_usd - entry.reserved_micro_usd)

            entry.actual_tokens = actual_tokens
            entry.actual_micro_usd = actual_usd
            entry.reasoning_overflow = reasoning_overflow
            entry.overage_tokens = token_overage
            entry.overage_micro_usd = usd_overage

            if late:
                entry.state = "settled_late"
            elif reasoning_overflow or token_overage > 0 or usd_overage > 0:
                entry.state = "settled_with_overage"
            else:
                entry.state = "settled"
            return actual_usd

    def mark_uncertain_timeout(self, reservation_id: str) -> None:
        """Keep reservation locked when a provider request times out after bytes left the socket."""
        with self._lock:
            entry = self._entries[reservation_id]
            if entry.state != "reserved":
                raise RuntimeError(f"Cannot quarantine reservation in state {entry.state}")
            entry.state = "uncertain_quarantined"

    def release_unsent(self, reservation_id: str) -> None:
        """Release budget ONLY when failure occurred strictly before network transmission."""
        with self._lock:
            entry = self._entries[reservation_id]
            if entry.state != "reserved":
                raise RuntimeError(f"Cannot release reservation in state {entry.state}")
            entry.state = "cancelled_pre_send"

    @property
    def is_cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def summary(self) -> dict[str, int]:
        with self._lock:
            settled_usd = sum(
                e.actual_micro_usd for e in self._entries.values() if e.state in _SETTLED_STATES
            )
            late_settled_usd = sum(
                e.actual_micro_usd for e in self._entries.values() if e.state == "settled_late"
            )
            overage_usd = sum(e.overage_micro_usd for e in self._entries.values())
            reasoning_overflows = sum(1 for e in self._entries.values() if e.reasoning_overflow)
            quarantined_usd = sum(
                e.reserved_micro_usd
                for e in self._entries.values()
                if e.state == "uncertain_quarantined"
            )
            in_flight_usd = sum(
                e.reserved_micro_usd for e in self._entries.values() if e.state == "reserved"
            )
            committed_usd = self._committed_micro_usd_unlocked()
            committed_tokens = self._committed_tokens_unlocked()
            return {
                "settled_micro_usd": settled_usd,
                "late_settled_micro_usd": late_settled_usd,
                "overage_micro_usd": overage_usd,
                "reasoning_overflow_count": reasoning_overflows,
                "uncertain_quarantined_micro_usd": quarantined_usd,
                "in_flight_reserved_micro_usd": in_flight_usd,
                "committed_micro_usd": committed_usd,
                "committed_tokens": committed_tokens,
                "remaining_micro_usd": max(0, self._max_micro_usd - committed_usd),
                "remaining_tokens": max(0, self._max_tokens - committed_tokens),
            }

    def _committed_micro_usd_unlocked(self) -> int:
        total = 0
        for e in self._entries.values():
            if e.state in _SETTLED_STATES:
                total += e.actual_micro_usd
            elif e.state in _COMMITTED_UNSETTLED_STATES:
                total += e.reserved_micro_usd
        return total

    def _committed_tokens_unlocked(self) -> int:
        total = 0
        for e in self._entries.values():
            if e.state in _SETTLED_STATES:
                total += e.actual_tokens
            elif e.state in _COMMITTED_UNSETTLED_STATES:
                total += e.reserved_tokens
        return total
