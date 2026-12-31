"""Compare declared business keys, preserving multiplicity and calendar-day changes."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date

from contracts import ContractError, cents


@dataclass(frozen=True)
class RowDifference:
    key: tuple[str | int | None, ...]
    expected_count: int
    observed_count: int
    reason: str
    baseline_delta_cents: int | None
    current_delta_cents: int | None


def group_rows(rows):
    groups = defaultdict(list)
    for *key, day, value in rows:
        if any(part is not None and type(part) not in (str, int) for part in key):
            raise ContractError("Business keys must be text or integer")
        if day is not None and type(day) is not date:
            raise ContractError("The period column must contain business dates")
        if value is not None:
            cents(value)
        groups[tuple(key)].append((day, value))
    # Keep out-of-period matches for a relevant key so a date shift counts once.
    return groups


def _reason(key, expected, observed):
    if None in key:
        return "null_business_key"
    if not expected:
        return "unexpected_key"
    if len(expected) != 1:
        return "duplicate_expected_key"
    if not observed:
        return "missing_key"
    if len(observed) != 1:
        return "fanout"
    (expected_day, expected_value), (observed_day, observed_value) = expected[0], observed[0]
    if expected_day is None or observed_day is None or expected_day != observed_day:
        return "business_date_shifted_or_null"
    if expected_value is None or observed_value is None:
        return "null_amount"
    if expected_value != observed_value:
        return "amount_mismatch"
    return None


def _contribution(rows, day):
    amounts = [value for row_day, value in rows if row_day == day]
    # A zero-cent row contributes zero on every possible day. Its invalid
    # date still violates the contract and requires manual review.
    if any(value is None for value in amounts) or any(
        row_day is None and value != 0 for row_day, value in rows
    ):
        return None
    return sum(amounts)


def row_diff(expected_rows, observed_rows, periods):
    """Group by business key and match the full union of keys from both sides."""
    expected, observed = (group_rows(rows) for rows in (expected_rows, observed_rows))
    for key in sorted(expected.keys() | observed.keys(), key=repr):
        a, b = expected.get(key, ()), observed.get(key, ())
        if not any(day is None or day in periods for day, _ in (*a, *b)):
            continue
        reason = _reason(key, a, b)
        if reason is None:
            continue
        amounts = []
        for day in periods:
            before, after = _contribution(a, day), _contribution(b, day)
            amounts.append(after - before if before is not None and after is not None else None)
        yield RowDifference(key, len(a), len(b), reason, *amounts)


def same_rows(left, right, periods):
    """Compare the active output to its persisted snapshot including duplicates."""
    return Counter(row for row in left if row[-2] in periods or row[-2] is None) == Counter(
        row for row in right if row[-2] in periods or row[-2] is None
    )
