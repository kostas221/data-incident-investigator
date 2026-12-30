"""Role-scoped turn-snapshot evidence visibility & order-independent merge (Section 05 / PR 06).

Implements Collaboration Tax & DataTrace protections:
1. Freeze visible evidence IDs at the start of each LLM response turn.
   If a model emits a tool_call AND submits a finding citing a new evidence ID
   in the SAME turn, submission is rejected (the model hasn't seen the tool output yet!).
2. Role isolation: Data Investigator cannot cite Pipeline Investigator evidence
   unless transferred via an explicit, logged HandoffPacket.
3. Deterministic finding merge: sorts by finding_id, deduplicates retries,
   and surfaces conflicting findings explicitly instead of letting arrival order win.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    run_id: str
    owner_role: str
    turn_created: int
    query_hash: str
    snapshot_hash: str


@dataclass(frozen=True)
class HandoffPacket:
    packet_id: str
    run_id: str
    from_role: str
    to_role: str
    shared_evidence_ids: tuple[str, ...]
    question: str
    turn_shared: int


@dataclass(frozen=True)
class FindingRecord:
    finding_id: str
    run_id: str
    role: str
    stage: str
    hypothesis: str
    mechanism: str
    evidence_refs: tuple[str, ...]
    status: str = "supported"  # "supported" | "inconclusive" | "refuted"


VALID_FINDING_STATUSES = frozenset({"supported", "inconclusive", "refuted"})


class TurnVisibilityGuard:
    """Tracks exact evidence visibility per (run_id, role, turn_index)."""

    def __init__(self, run_id: str) -> None:
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("run_id must be a non-empty string")
        self._run_id = run_id
        self._evidence: dict[str, EvidenceRecord] = {}
        self._handoffs: list[HandoffPacket] = []
        self._closed = False
        self._late_submissions: list[tuple[str, int, str]] = []

    @property
    def is_closed(self) -> bool:
        return self._closed

    @property
    def late_submissions(self) -> tuple[tuple[str, int, str], ...]:
        return tuple(self._late_submissions)

    def close_run(self) -> None:
        """Freeze the run so late worker submissions are logged to history only."""
        self._closed = True

    def register_tool_evidence(self, record: EvidenceRecord) -> None:
        if record.run_id != self._run_id:
            raise ValueError(f"Cross-run evidence registration blocked: {record.run_id}")
        if record.turn_created < 0:
            raise ValueError(f"turn_created must be >= 0, got {record.turn_created}")
        if record.evidence_id in self._evidence:
            raise ValueError(f"Duplicate evidence_id: {record.evidence_id}")
        self._evidence[record.evidence_id] = record

    def record_handoff(self, packet: HandoffPacket) -> None:
        if packet.run_id != self._run_id:
            raise ValueError("Cross-run handoff blocked.")
        if packet.from_role == packet.to_role:
            raise ValueError("Self-handoff is not permitted.")
        if not packet.shared_evidence_ids:
            raise ValueError("Handoff packet must share at least one evidence_id.")
        if packet.turn_shared < 0:
            raise ValueError("turn_shared must be >= 0.")
        for eid in packet.shared_evidence_ids:
            ev = self._evidence.get(eid)
            if ev is None:
                raise ValueError(f"Handoff references unknown evidence_id: {eid}")
            if ev.owner_role != packet.from_role:
                raise PermissionError(
                    f"Role {packet.from_role} cannot hand off unowned evidence {eid}"
                )
            if ev.turn_created >= packet.turn_shared:
                raise PermissionError(
                    f"Evidence {eid} created at turn {ev.turn_created} not yet visible at turn {packet.turn_shared}"
                )
        self._handoffs.append(packet)

    def visible_refs_at_turn_start(self, *, role: str, response_turn: int) -> frozenset[str]:
        """Return immutable set of evidence IDs visible BEFORE the model starts `response_turn`."""
        visible: set[str] = set()
        for eid, ev in self._evidence.items():
            if ev.owner_role == role and ev.turn_created < response_turn:
                visible.add(eid)
        for hp in self._handoffs:
            if hp.to_role == role and hp.turn_shared < response_turn:
                visible.update(hp.shared_evidence_ids)
        return frozenset(visible)

    def validate_submission(
        self,
        *,
        finding: FindingRecord,
        response_turn: int,
        emitted_tool_calls_in_same_turn: bool = False,
    ) -> tuple[bool, str | None]:
        """Validate that a submitted finding cites only evidence already seen by this role."""
        if self._closed:
            self._late_submissions.append((finding.finding_id, response_turn, finding.role))
            return False, "late_submission_after_run_closed"
        if finding.run_id != self._run_id:
            return False, "cross_run_finding_rejected"
        if response_turn <= 0:
            return False, "invalid_response_turn"
        if finding.status not in VALID_FINDING_STATUSES:
            return False, f"invalid_finding_status:{finding.status}"
        if emitted_tool_calls_in_same_turn:
            return False, "same_turn_tool_call_and_submission_rejected"
        if not finding.evidence_refs:
            return False, "empty_evidence_refs"

        allowed = self.visible_refs_at_turn_start(role=finding.role, response_turn=response_turn)
        for ref in finding.evidence_refs:
            if ref not in self._evidence:
                return False, f"unknown_evidence_ref:{ref}"
            if ref not in allowed:
                return False, f"invisible_or_same_turn_evidence_ref:{ref}"
        return True, None


@dataclass(frozen=True)
class MergedFindingsResult:
    findings: tuple[FindingRecord, ...]
    conflicts: tuple[tuple[str, str, str], ...]  # (stage, finding_id_a, finding_id_b)
    duplicate_deliveries_ignored: int


def merge_worker_findings(findings: Iterable[FindingRecord]) -> MergedFindingsResult:
    """Deterministically merge parallel worker findings without arrival-order bias."""
    by_id: dict[str, FindingRecord] = {}
    duplicates = 0

    for item in findings:
        existing = by_id.get(item.finding_id)
        if existing is not None:
            if existing == item:
                duplicates += 1
                continue
            raise ValueError(f"Mutated finding payload for same finding_id: {item.finding_id}")
        by_id[item.finding_id] = item

    ordered = tuple(by_id[fid] for fid in sorted(by_id))

    # Detect stage-level mechanism conflicts among supported findings.
    conflicts: list[tuple[str, str, str]] = []
    supported: Sequence[FindingRecord] = [f for f in ordered if f.status == "supported"]
    for i, left in enumerate(supported):
        for right in supported[i + 1 :]:
            if left.stage == right.stage and left.mechanism != right.mechanism:
                conflicts.append((left.stage, left.finding_id, right.finding_id))

    return MergedFindingsResult(
        findings=ordered,
        conflicts=tuple(conflicts),
        duplicate_deliveries_ignored=duplicates,
    )
