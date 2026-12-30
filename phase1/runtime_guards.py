"""Phase 06 runtime reliability guards: strict finding parsing, cancellation, and guarded LLM dispatch.

Integrates `TurnVisibilityGuard` and `ReservationLedger` with the failure taxonomy
defined in Section 05 of the implementation plan:
  OK | OK_EMPTY | UNAVAILABLE | TRANSIENT_ERROR | PERMANENT_ERROR | TIMEOUT

Guarantees:
- Strict JSON decoding (no duplicate keys, no NaN/Infinity, no unknown fields, exact types).
- Atomic pre-send cost/token reservation (including 2026 reasoning & cached input tokens).
- Pre-send failures release budget; post-send timeouts quarantine budget (`uncertain_quarantined`).
- At most one technical retry on recognized `TRANSIENT_ERROR` (within budget and deadline).
- Cancellation or closed-run late responses are recorded in history and never mutate the report.
"""
from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from dii_v1_1_kit.evidence_visibility import (
    VALID_FINDING_STATUSES,
    FindingRecord,
    TurnVisibilityGuard,
)
from dii_v1_1_kit.reservations import (
    BudgetExceededError,
    ReservationLedger,
    TokenReservationRequest,
)


class CallStatus(str, Enum):
    OK = "OK"
    OK_EMPTY = "OK_EMPTY"
    UNAVAILABLE = "UNAVAILABLE"
    TRANSIENT_ERROR = "TRANSIENT_ERROR"
    PERMANENT_ERROR = "PERMANENT_ERROR"
    TIMEOUT = "TIMEOUT"


class MalformedFindingError(ValueError):
    """Raised when an agent emits malformed or schema-violating finding JSON."""


class PreSendError(RuntimeError):
    """Failure strictly before network transmission (safe to release reserved budget)."""


class TransientProviderError(RuntimeError):
    """Recognized transient provider failure (eligible for at most one technical retry)."""


class PermanentProviderError(RuntimeError):
    """Non-retryable provider failure."""


class UnavailableProviderError(RuntimeError):
    """Tool or provider is unavailable."""


_REQUIRED_FINDING_FIELDS = frozenset({
    "finding_id",
    "stage",
    "hypothesis",
    "mechanism",
    "evidence_refs",
})
_OPTIONAL_FINDING_FIELDS = frozenset({"status", "run_id", "role"})
_ALLOWED_FINDING_FIELDS = _REQUIRED_FINDING_FIELDS | _OPTIONAL_FINDING_FIELDS


def _reject_constant(token: str) -> Any:
    raise MalformedFindingError(f"Non-standard JSON constant rejected: {token}")


def _unique_object_pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in items:
        if key in obj:
            raise MalformedFindingError(f"Duplicate JSON field: {key}")
        obj[key] = value
    return obj


def _require_nonempty_str(data: Mapping[str, Any], field_name: str) -> str:
    value = data.get(field_name)
    if type(value) is not str or not value.strip():
        raise MalformedFindingError(f"Field `{field_name}` must be a non-empty string")
    return value


def parse_finding_json(
    raw: str | bytes,
    *,
    expected_run_id: str,
    expected_role: str,
    max_bytes: int = 32_768,
) -> FindingRecord:
    """Strictly parse a model-emitted finding JSON object into an immutable `FindingRecord`."""
    payload = raw.encode("utf-8") if isinstance(raw, str) else raw
    if not isinstance(payload, (bytes, bytearray)):
        raise MalformedFindingError("Expected JSON text or bytes")
    if len(payload) == 0 or len(payload) > max_bytes:
        raise MalformedFindingError(f"JSON payload size out of bounds: {len(payload)} bytes")
    try:
        decoded = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_object_pairs,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MalformedFindingError(f"Malformed finding JSON: {exc}") from exc

    if type(decoded) is not dict:
        raise MalformedFindingError("Finding payload must be a JSON object")

    unknown = set(decoded) - _ALLOWED_FINDING_FIELDS
    if unknown:
        raise MalformedFindingError(f"Unknown finding fields rejected: {sorted(unknown)}")
    missing = _REQUIRED_FINDING_FIELDS - set(decoded)
    if missing:
        raise MalformedFindingError(f"Missing required finding fields: {sorted(missing)}")

    run_id = decoded.get("run_id", expected_run_id)
    role = decoded.get("role", expected_role)
    if type(run_id) is not str or run_id != expected_run_id:
        raise MalformedFindingError("Finding run_id does not match active run")
    if type(role) is not str or role != expected_role:
        raise MalformedFindingError("Finding role does not match active worker role")

    finding_id = _require_nonempty_str(decoded, "finding_id")
    stage = _require_nonempty_str(decoded, "stage")
    hypothesis = _require_nonempty_str(decoded, "hypothesis")
    mechanism = _require_nonempty_str(decoded, "mechanism")

    raw_refs = decoded["evidence_refs"]
    if type(raw_refs) is not list or not raw_refs:
        raise MalformedFindingError("`evidence_refs` must be a non-empty JSON array of strings")
    refs: list[str] = []
    for item in raw_refs:
        if type(item) is not str or not item.strip():
            raise MalformedFindingError("Each item in `evidence_refs` must be a non-empty string")
        if item in refs:
            raise MalformedFindingError(f"Duplicate evidence ref in finding: {item}")
        refs.append(item)

    status = decoded.get("status", "supported")
    if type(status) is not str or status not in VALID_FINDING_STATUSES:
        raise MalformedFindingError(f"Invalid finding status: {status!r}")

    return FindingRecord(
        finding_id=finding_id,
        run_id=run_id,
        role=role,
        stage=stage,
        hypothesis=hypothesis,
        mechanism=mechanism,
        evidence_refs=tuple(refs),
        status=status,
    )


@dataclass(frozen=True)
class ProviderResponse:
    raw_json: str | None
    uncached_input_tokens: int
    output_tokens: int
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    emitted_tool_calls: bool = False


@dataclass(frozen=True)
class GuardedCallResult:
    status: CallStatus
    reservation_id: str
    accepted_finding: FindingRecord | None = None
    rejection_reason: str | None = None
    late_arrival: bool = False
    attempts: int = 1
    actual_micro_usd: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0


@dataclass
class RunHistory:
    """Append-only history preserving late arrivals without mutating the finalized report."""

    _lock: threading.Lock = field(default_factory=threading.Lock)
    _late_responses: list[dict[str, Any]] = field(default_factory=list)

    def record_late(self, *, reservation_id: str, role: str, reason: str, raw_json: str | None) -> None:
        with self._lock:
            self._late_responses.append(
                {
                    "reservation_id": reservation_id,
                    "role": role,
                    "reason": reason,
                    "raw_json": raw_json,
                }
            )

    @property
    def late_responses(self) -> tuple[dict[str, Any], ...]:
        with self._lock:
            return tuple(dict(item) for item in self._late_responses)


def guarded_llm_dispatch(
    *,
    ledger: ReservationLedger,
    visibility: TurnVisibilityGuard,
    history: RunHistory,
    run_id: str,
    role: str,
    response_turn: int,
    reservation_id_prefix: str,
    estimated_input_tokens: int,
    max_output_tokens: int,
    max_reasoning_tokens: int,
    invoke: Callable[[], ProviderResponse],
    deadline_monotonic: float | None = None,
    allow_transient_retry: bool = True,
) -> GuardedCallResult:
    """Execute one LLM step with atomic reservation, strict parsing, visibility, and cancellation."""
    max_attempts = 2 if allow_transient_retry else 1
    last_status = CallStatus.UNAVAILABLE
    last_res_id = f"{reservation_id_prefix}_a1"

    for attempt in range(1, max_attempts + 1):
        res_id = f"{reservation_id_prefix}_a{attempt}"
        last_res_id = res_id

        if visibility.is_closed or ledger.is_cancelled:
            return GuardedCallResult(
                status=CallStatus.UNAVAILABLE,
                reservation_id=res_id,
                rejection_reason="run_closed_or_cancelled_before_dispatch",
                attempts=attempt,
            )

        req = TokenReservationRequest(
            reservation_id=res_id,
            role=role,
            estimated_input_tokens=estimated_input_tokens,
            max_output_tokens=max_output_tokens,
            max_reasoning_tokens=max_reasoning_tokens,
        )
        try:
            ledger.reserve(req)
        except BudgetExceededError as exc:
            return GuardedCallResult(
                status=CallStatus.UNAVAILABLE,
                reservation_id=res_id,
                rejection_reason=str(exc),
                attempts=attempt,
            )

        try:
            resp = invoke()
        except PreSendError as exc:
            ledger.release_unsent(res_id)
            return GuardedCallResult(
                status=CallStatus.UNAVAILABLE,
                reservation_id=res_id,
                rejection_reason=f"pre_send_error:{exc}",
                attempts=attempt,
            )
        except TimeoutError as exc:
            ledger.mark_uncertain_timeout(res_id)
            return GuardedCallResult(
                status=CallStatus.TIMEOUT,
                reservation_id=res_id,
                rejection_reason=f"post_send_timeout_quarantined:{exc}",
                attempts=attempt,
            )
        except TransientProviderError as exc:
            # Provider dropped after send without usage receipt -> quarantine budget before any retry.
            ledger.mark_uncertain_timeout(res_id)
            last_status = CallStatus.TRANSIENT_ERROR
            if attempt < max_attempts and not ledger.is_cancelled and not visibility.is_closed:
                continue
            return GuardedCallResult(
                status=last_status,
                reservation_id=res_id,
                rejection_reason=f"transient_error:{exc}",
                attempts=attempt,
            )
        except UnavailableProviderError as exc:
            ledger.mark_uncertain_timeout(res_id)
            return GuardedCallResult(
                status=CallStatus.UNAVAILABLE,
                reservation_id=res_id,
                rejection_reason=f"unavailable:{exc}",
                attempts=attempt,
            )
        except PermanentProviderError as exc:
            ledger.mark_uncertain_timeout(res_id)
            return GuardedCallResult(
                status=CallStatus.PERMANENT_ERROR,
                reservation_id=res_id,
                rejection_reason=f"permanent_error:{exc}",
                attempts=attempt,
            )

        expired = deadline_monotonic is not None and time.monotonic() >= deadline_monotonic
        is_late = visibility.is_closed or ledger.is_cancelled or expired

        actual_usd = ledger.settle_success(
            res_id,
            uncached_input_tokens=resp.uncached_input_tokens,
            cached_input_tokens=resp.cached_input_tokens,
            output_tokens=resp.output_tokens,
            reasoning_tokens=resp.reasoning_tokens,
            late=is_late,
        )

        actual_input = resp.uncached_input_tokens + resp.cached_input_tokens
        if is_late:
            reason = (
                "deadline_expired_late_response"
                if expired
                else "cancelled_or_closed_late_response"
            )
            history.record_late(
                reservation_id=res_id,
                role=role,
                reason=reason,
                raw_json=resp.raw_json,
            )
            return GuardedCallResult(
                status=CallStatus.TIMEOUT if expired else CallStatus.UNAVAILABLE,
                reservation_id=res_id,
                rejection_reason=reason,
                late_arrival=True,
                attempts=attempt,
                actual_micro_usd=actual_usd,
                input_tokens=actual_input,
                output_tokens=resp.output_tokens,
                reasoning_tokens=resp.reasoning_tokens,
            )

        if resp.raw_json is None or not resp.raw_json.strip():
            return GuardedCallResult(
                status=CallStatus.OK_EMPTY,
                reservation_id=res_id,
                attempts=attempt,
                actual_micro_usd=actual_usd,
                input_tokens=actual_input,
                output_tokens=resp.output_tokens,
                reasoning_tokens=resp.reasoning_tokens,
            )

        try:
            finding = parse_finding_json(
                resp.raw_json,
                expected_run_id=run_id,
                expected_role=role,
            )
        except MalformedFindingError as exc:
            return GuardedCallResult(
                status=CallStatus.PERMANENT_ERROR,
                reservation_id=res_id,
                rejection_reason=f"malformed_json:{exc}",
                attempts=attempt,
                actual_micro_usd=actual_usd,
                input_tokens=actual_input,
                output_tokens=resp.output_tokens,
                reasoning_tokens=resp.reasoning_tokens,
            )

        ok, why = visibility.validate_submission(
            finding=finding,
            response_turn=response_turn,
            emitted_tool_calls_in_same_turn=resp.emitted_tool_calls,
        )
        if not ok:
            return GuardedCallResult(
                status=CallStatus.PERMANENT_ERROR,
                reservation_id=res_id,
                rejection_reason=why,
                attempts=attempt,
                actual_micro_usd=actual_usd,
                input_tokens=actual_input,
                output_tokens=resp.output_tokens,
                reasoning_tokens=resp.reasoning_tokens,
            )

        return GuardedCallResult(
            status=CallStatus.OK,
            reservation_id=res_id,
            accepted_finding=finding,
            attempts=attempt,
            actual_micro_usd=actual_usd,
            input_tokens=actual_input,
            output_tokens=resp.output_tokens,
            reasoning_tokens=resp.reasoning_tokens,
        )

    return GuardedCallResult(status=last_status, reservation_id=last_res_id, attempts=max_attempts)
