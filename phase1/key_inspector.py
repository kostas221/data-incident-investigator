"""D4: Opaque structural key inspection & evidence provenance ledger.

Exposes only structural properties (arity, types, NULL, whitespace, case variants,
Unicode NFC normalization, collisions, multiplicity) under per-run opaque IDs —
never leaking raw values or synthetic PII into prompts, tool outputs, or traces.
"""
from __future__ import annotations

import hashlib
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any


def _opaque_key_id(run_id: str, index: int, key_parts: tuple[Any, ...]) -> str:
    digest = hashlib.sha256(f"{run_id}:{index}:{key_parts!r}".encode("utf-8")).hexdigest()[:8]
    return f"k{index:04d}_{digest}"


def inspect_key_structure(
    rows: Sequence[Sequence[Any]],
    *,
    run_id: str,
    key_width: int,
) -> dict[str, Any]:
    """Summarize structural anomalies per opaque ID without ever emitting raw key values."""
    if key_width < 1:
        raise ValueError("key_width must be >= 1")
    by_exact: Counter[tuple[Any, ...]] = Counter()
    folded_map: dict[tuple[str, ...], set[tuple[Any, ...]]] = defaultdict(set)

    for row in rows:
        if len(row) < key_width:
            raise ValueError("Row shorter than declared key_width")
        key = tuple(row[:key_width])
        by_exact[key] += 1
        norm_key = tuple(
            "__NULL__"
            if part is None
            else unicodedata.normalize("NFC", part).strip().casefold()
            if isinstance(part, str)
            else str(part)
            for part in key
        )
        folded_map[norm_key].add(key)

    findings: list[dict[str, Any]] = []
    summary_counts: Counter[str] = Counter()
    for idx, (key, count) in enumerate(sorted(by_exact.items(), key=lambda item: repr(item[0])), start=1):
        norm_key = tuple(
            "__NULL__"
            if part is None
            else unicodedata.normalize("NFC", part).strip().casefold()
            if isinstance(part, str)
            else str(part)
            for part in key
        )
        peers = folded_map[norm_key]
        has_null = any(p is None for p in key)
        has_whitespace = any(isinstance(p, str) and p != p.strip() for p in key)
        has_case_variant = len({tuple(p.lower() if isinstance(p, str) else p for p in k) for k in peers}) < len(peers) or (
            len(peers) > 1 and any(isinstance(p, str) for p in key)
        )
        has_non_ascii = any(isinstance(p, str) and not p.isascii() for p in key)
        needs_nfc = any(isinstance(p, str) and unicodedata.normalize("NFC", p) != p for p in key)
        collision_count = len(peers) - 1
        types = [type(p).__name__ for p in key]
        if has_null:
            summary_counts["null_keys"] += 1
        if has_whitespace:
            summary_counts["whitespace_keys"] += 1
        if has_case_variant:
            summary_counts["case_or_format_collisions"] += 1
        if needs_nfc:
            summary_counts["nfc_normalization_needed"] += 1
        if collision_count > 0:
            summary_counts["colliding_keys"] += 1
        if count > 1:
            summary_counts["duplicate_exact_keys"] += 1
        findings.append({
            "opaque_id": _opaque_key_id(run_id, idx, key),
            "arity": len(key),
            "field_types": types,
            "multiplicity": count,
            "has_null": has_null,
            "has_whitespace": has_whitespace,
            "has_case_variant": has_case_variant,
            "has_non_ascii": has_non_ascii,
            "needs_nfc_normalization": needs_nfc,
            "collision_count": collision_count,
        })

    return {
        "run_id": run_id,
        "key_width": key_width,
        "distinct_keys": len(by_exact),
        "total_rows": sum(by_exact.values()),
        "summary": dict(summary_counts),
        "items": findings,
    }


@dataclass(frozen=True)
class EvidenceEntry:
    evidence_id: str
    snapshot_hash: str
    tool: str
    role: str
    first_visible_turn: int


@dataclass(frozen=True)
class HandoffEvent:
    from_role: str
    to_role: str
    purpose: str
    scoped_ids: tuple[str, ...]
    turn: int


@dataclass
class ProvenanceLedger:
    """Tracks per-claim evidence visibility, scoped handoffs, and the max-1 recheck rule."""

    snapshot_hash: str
    max_rechecks: int = 1
    handoff_enabled: bool = True
    evidence: dict[str, EvidenceEntry] = field(default_factory=dict)
    handoffs: list[HandoffEvent] = field(default_factory=list)
    rechecks_used: int = 0

    def record_evidence(self, *, evidence_id: str, tool: str, role: str, turn: int) -> None:
        if evidence_id not in self.evidence:
            self.evidence[evidence_id] = EvidenceEntry(
                evidence_id=evidence_id,
                snapshot_hash=self.snapshot_hash,
                tool=tool,
                role=role,
                first_visible_turn=turn,
            )

    def record_handoff(
        self,
        *,
        from_role: str,
        to_role: str,
        purpose: str,
        scoped_ids: Sequence[str],
        turn: int,
    ) -> None:
        if not self.handoff_enabled:
            raise PermissionError("handoff_disabled")
        for eid in scoped_ids:
            entry = self.evidence.get(eid)
            if entry is None or entry.role != from_role or entry.first_visible_turn >= turn:
                raise ValueError(f"evidence_not_visible_for_handoff:{eid}")
        self.handoffs.append(
            HandoffEvent(
                from_role=from_role,
                to_role=to_role,
                purpose=purpose,
                scoped_ids=tuple(scoped_ids),
                turn=turn,
            )
        )

    def request_recheck(self, reason: str) -> bool:
        """Allow at most `max_rechecks` targeted rechecks; return False when caller must abstain."""
        if self.rechecks_used >= self.max_rechecks:
            return False
        self.rechecks_used += 1
        return True

    def verify_claim(
        self,
        *,
        role: str,
        claim_turn: int,
        cited_evidence_ids: Sequence[str],
        required_evidence_ids: Sequence[str],
    ) -> tuple[bool, str]:
        """Reject unsupported claims even when numeric totals happen to match."""
        cited = set(cited_evidence_ids)
        required = set(required_evidence_ids)
        if not required <= cited:
            return False, "missing_required_evidence"
        for eid in cited:
            entry = self.evidence.get(eid)
            if entry is None:
                return False, f"unknown_evidence:{eid}"
            if entry.snapshot_hash != self.snapshot_hash:
                return False, f"snapshot_mismatch:{eid}"
            if entry.role == role:
                if entry.first_visible_turn >= claim_turn:
                    return False, f"same_turn_citation:{eid}"
            else:
                shared = any(
                    h.to_role == role and eid in h.scoped_ids and h.turn < claim_turn
                    for h in self.handoffs
                )
                if not shared:
                    return False, f"unshared_cross_role_evidence:{eid}"
        return True, "ok_grounded"

    def to_summary(self) -> dict[str, Any]:
        return {
            "snapshot_hash": self.snapshot_hash,
            "evidence_count": len(self.evidence),
            "handoff_count": len(self.handoffs),
            "rechecks_used": self.rechecks_used,
            "handoff_enabled": self.handoff_enabled,
        }
