"""Rule-first investigation with a bounded LangGraph fan-out and verified findings."""
from __future__ import annotations

import hashlib
import json
import operator
import time
import uuid
from collections.abc import Callable
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from queue import Empty, Queue
from threading import Thread
from typing import Annotated, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from dii_v1_1_kit.evidence_visibility import (
    EvidenceRecord,
    HandoffPacket,
    TurnVisibilityGuard,
    merge_worker_findings,
)
from dii_v1_1_kit.otel_genai import GenAISpanRecorder
from dii_v1_1_kit.reservations import ReservationLedger
from runtime_guards import (
    CallStatus,
    GuardedCallResult,
    PermanentProviderError,
    PreSendError,
    ProviderResponse,
    RunHistory,
    TransientProviderError,
    UnavailableProviderError,
    guarded_llm_dispatch,
)

Axis = Literal["data", "pipeline"]
RECHECK_QUESTION = "Check that the affected business keys reconcile to the version comparison."
MECHANISMS = {"data": "source_change", "pipeline": "pipeline_version_effect"}
REQUIRED = {"data": {"source_control"}, "pipeline": {"version_comparison", "affected_keys"}}


@dataclass(frozen=True)
class Decision:
    route: str
    unresolved: tuple[Axis, ...]
    reason: str


@dataclass(frozen=True)
class Assignment:
    role: str
    axis: Axis
    turn: int
    question: str


@dataclass(frozen=True)
class Outcome:
    assignment: Assignment
    result: GuardedCallResult


@dataclass(frozen=True)
class WorkerInput:
    assignment: Assignment
    stage: str
    evidence: dict
    deadline: float


Provider = Callable[[WorkerInput], ProviderResponse]


def route_investigation(report, mode="auto", *, team_enabled=False):
    """Use known evidence availability and independent hypotheses to assign work."""
    if mode not in {"auto", "rules", "single", "team"}:
        raise ValueError(f"Unknown investigation mode: {mode}")
    if report["verdict"] == "abstained":
        return Decision("rules", (), report["reason"])
    by_effect = {effect["kind"] for effect in report["effects"]}
    available: tuple[Axis, ...] = tuple(axis for axis, available in (
        ("data", report["source_control_cents"] is not None),
        ("pipeline", bool(report["affected_keys_count"] or "pipeline_version_effect" in by_effect)),
    ) if available)
    if mode == "rules" or not available:
        return Decision("rules", (), "no_additional_supported_investigation_needed")
    if mode == "auto" and report["verdict"] == "complete" and "pipeline" not in available:
        return Decision("rules", (), "source_replay_resolves_alert")
    if mode == "team" or (mode == "auto" and team_enabled and len(available) == 2):
        return Decision("team" if len(available) == 2 else "single", available,
                        "independent_source_and_pipeline_evidence" if len(available) == 2 else "one_available_hypothesis")
    reason = "single_requested" if mode == "single" else (
        "team_policy_disabled" if len(available) == 2 else "one_available_hypothesis"
    )
    return Decision("single", available, reason)


def evidence_status(axis, evidence):
    """Check a hypothesis against its visible inputs, including zero and offsetting changes."""
    if not REQUIRED[axis] <= evidence.keys():
        return "inconclusive"
    if axis == "data":
        totals = evidence["source_control"]
        if not totals or len(totals) != 2 or any(type(n) is not int for n in totals):
            return "inconclusive"
        return "supported" if totals[0] != totals[1] else "refuted"
    matrix, rows = evidence["version_comparison"], evidence["affected_keys"]
    for period in ("baseline", "current"):
        old, new = (matrix.get(f"{version}_on_{period}_cents") for version in ("old", "new"))
        changes = [r.get(f"{period}_delta_cents") for r in rows]
        if (type(old) is not int or type(new) is not int
                or any(type(n) is not int for n in changes) or sum(changes) != new - old):
            return "inconclusive"
    if any(row["reason"] in {"duplicate_expected_key", "null_business_key"} for row in rows):
        return "inconclusive"
    return "supported" if rows else "refuted"


def offline_provider(request: WorkerInput) -> ProviderResponse:
    """Deterministic simulated responses based only on the evidence exposed to this worker."""
    task = request.assignment
    result = {
        "finding_id": f"{task.role}:{task.axis}:{task.turn}",
        "stage": request.stage,
        "hypothesis": task.axis,
        "mechanism": MECHANISMS[task.axis],
        "evidence_refs": list(request.evidence),
        "status": evidence_status(task.axis, request.evidence),
    }
    return ProviderResponse(json.dumps(result), uncached_input_tokens=0, output_tokens=0)


def bounded_provider(provider: Provider, request: WorkerInput) -> ProviderResponse:
    """Leave a blocked provider behind at the deadline without sharing live run state."""
    remaining = request.deadline - time.monotonic()
    if remaining <= 0:
        raise PreSendError("Investigation deadline expired")
    response = Queue(maxsize=1)

    def invoke():
        try:
            answer = provider(request)
            if not isinstance(answer, ProviderResponse):
                raise TypeError("Worker returned an invalid response")
            response.put(answer)
        except (PreSendError, TimeoutError, TransientProviderError,
                UnavailableProviderError, PermanentProviderError) as exc:
            response.put(exc)
        except Exception as exc:  # noqa: BLE001 - translate arbitrary provider errors at the thread boundary
            response.put(PermanentProviderError(type(exc).__name__))

    Thread(target=invoke, daemon=True).start()
    try:
        value = response.get(timeout=max(0, request.deadline - time.monotonic()))
    except Empty as exc:
        raise TimeoutError("Worker exceeded the investigation deadline") from exc
    if isinstance(value, Exception):
        raise value
    return value


class State(TypedDict, total=False):
    outcomes: Annotated[list[Outcome], operator.add]
    recheck: Assignment | None
    handoff: HandoffPacket | None
    recheck_trigger: str
    verification: dict


class Investigation:
    def __init__(self, report, decision, provider, *, timeout_s, max_tokens, run_id=None, emit=None):
        self.report = report
        self.decision = decision
        self.provider = provider
        self.run_id = run_id or uuid.uuid4().hex
        self.emit = emit
        start = time.monotonic()
        self.deadline = start + timeout_s
        self.initial_deadline = start + timeout_s * 0.6
        self.ledger = ReservationLedger(pricing=None, max_total_micro_usd=0, max_total_tokens=max_tokens,
                                        deadline_monotonic=self.deadline)
        self.visibility = TurnVisibilityGuard(self.run_id)
        self.history = RunHistory()
        self.trace = GenAISpanRecorder(run_id=self.run_id)
        self.evidence = {}

    def record(self, ref, owner, turn, value):
        digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
        self.visibility.register_tool_evidence(EvidenceRecord(
            ref, self.run_id, owner, turn, digest, self.report["input_sha256"]["snapshot"],
        ))
        self.evidence[ref] = value

    def stage(self, axis):
        return "source" if axis == "data" else "pipeline"

    def schedule(self, _state):
        if self.decision.route == "rules":
            return "finalize"
        tasks = [Assignment(axis if self.decision.route == "team" else "single", axis, 1,
                            f"Investigate the {axis} contribution.") for axis in self.decision.unresolved]
        for task in tasks:
            if task.axis == "data":
                self.record("source_control", task.role, 0, self.report["source_control_cents"])
            else:
                self.record("version_comparison", task.role, 0, self.report["matrix_cents"])
                if task.role == "single":
                    self.record("affected_keys", task.role, 0, self.report["row_diff"])
        if self.decision.route == "single":
            self.single_tasks = tasks
            return "single"
        return [Send("worker", task) for task in tasks]

    def dispatch(self, task):
        if self.emit:
            self.emit("recheck" if task.turn > 1 else "worker_started",
                      role=task.role, axis=task.axis, turn=task.turn)
        refs = self.visibility.visible_refs_at_turn_start(role=task.role, response_turn=task.turn)
        if task.role == "single":
            refs &= REQUIRED[task.axis]
        deadline = self.initial_deadline if self.decision.route == "team" and task.turn == 1 else self.deadline
        request = WorkerInput(task, self.stage(task.axis), {ref: deepcopy(self.evidence[ref]) for ref in sorted(refs)},
                              deadline)
        with self.trace.agent_span(agent_name=task.role, operation="invoke_agent", parent_span_id=self.parent,
                                   task_hypothesis=task.question, extra_attributes={
                                       "dii.axis": task.axis, "dii.turn": task.turn, "dii.simulated": True,
                                   }) as span:
            result = guarded_llm_dispatch(
                ledger=self.ledger, visibility=self.visibility, history=self.history, run_id=self.run_id,
                role=task.role, response_turn=task.turn, reservation_id_prefix=f"{task.role}-{task.axis}-{task.turn}",
                estimated_input_tokens=256, max_output_tokens=256, max_reasoning_tokens=0,
                invoke=lambda: bounded_provider(self.provider, request), deadline_monotonic=deadline,
            )
            if result.accepted_finding and not refs.issuperset(result.accepted_finding.evidence_refs):
                result = replace(result, status=CallStatus.PERMANENT_ERROR, accepted_finding=None,
                                 rejection_reason="reference_not_in_request")
            if result.accepted_finding:
                result = replace(result, accepted_finding=replace(
                    result.accepted_finding, finding_id=f"{task.role}:{task.axis}:{task.turn}",
                ))
            span.attributes["dii.call.status"] = result.status.value
            span.attributes["gen_ai.request.model"] = "offline_simulated"
            span.attributes["gen_ai.usage.input_tokens"] = result.input_tokens
            span.attributes["gen_ai.usage.output_tokens"] = result.output_tokens
            span.attributes["gen_ai.response.finish_reasons"] = (
                "stop" if result.status in {CallStatus.OK, CallStatus.OK_EMPTY} else result.status.value.lower()
            )
            if result.status not in {CallStatus.OK, CallStatus.OK_EMPTY}:
                span.status = "ERROR"
                span.attributes["error.type"] = result.status.value
        if self.emit:
            self.emit("worker_finished", role=task.role, axis=task.axis, turn=task.turn, status=result.status.value)
        return Outcome(task, result)

    def single(self, _state):
        return {"outcomes": [self.dispatch(task) for task in self.single_tasks]}

    def worker(self, task):
        return {"outcomes": [self.dispatch(task)]}

    def join(self, state):
        """A recheck requires a valid earlier pipeline finding and a missing row-level proof."""
        tasks = {item.assignment.axis: item for item in state["outcomes"]}
        pipeline = tasks.get("pipeline")
        if pipeline is None or self.decision.route != "team":
            return {}
        finding = pipeline.result.accepted_finding
        if not (finding and finding.status != "refuted"
                and self.matches(pipeline, finding) and "version_comparison" in finding.evidence_refs
                and "affected_keys" not in finding.evidence_refs and self.report["affected_keys_count"]):
            return {}
        data = tasks.get("data")
        handoff = None
        if data and (source := data.result.accepted_finding) and self.supports(data, source):
            handoff = HandoffPacket("source-to-pipeline", self.run_id, "data", "pipeline",
                                    ("source_control",), RECHECK_QUESTION, 2)
            self.visibility.record_handoff(handoff)
        self.record("affected_keys", "pipeline", 2, self.report["row_diff"])
        return {"recheck": Assignment("pipeline", "pipeline", 3, RECHECK_QUESTION),
                "recheck_trigger": finding.finding_id, "handoff": handoff}

    def recheck(self, state):
        attrs = {"dii.trigger_finding_id": state["recheck_trigger"]}
        if state.get("handoff"):
            attrs["dii.handoff_id"] = state["handoff"].packet_id
        with self.trace.agent_span(agent_name="pipeline", operation="recheck", parent_span_id=self.parent,
                                   extra_attributes=attrs):
            return self.worker(state["recheck"])

    def matches(self, outcome, finding):
        axis = outcome.assignment.axis
        return (finding.hypothesis == axis and finding.stage == self.stage(axis)
                and finding.mechanism == MECHANISMS[axis])

    def supports(self, outcome, finding):
        axis = outcome.assignment.axis
        expected = "supported" if any(e["kind"] == MECHANISMS[axis] for e in self.report["effects"]) else "refuted"
        return (self.matches(outcome, finding) and finding.status == expected
                and evidence_status(axis, self.evidence) == expected
                and REQUIRED[outcome.assignment.axis].issubset(finding.evidence_refs))

    def finalize(self, state):
        outcomes = sorted(state.get("outcomes", []), key=lambda o: (o.assignment.turn, o.assignment.axis))
        merged = merge_worker_findings(
            o.result.accepted_finding for o in outcomes if o.result.accepted_finding is not None
        )
        verified = {o.assignment.axis for o in outcomes
                    if (f := o.result.accepted_finding) is not None and self.supports(o, f)}
        if self.decision.route == "rules":
            effects = self.report["effects"]
        else:
            effects = [effect for effect in self.report["effects"]
                       if any(MECHANISMS[axis] == effect["kind"] for axis in verified)]
        delta = self.report["observed_delta_cents"]
        residual = delta - sum(effect["cents"] for effect in effects)
        unresolved = sorted(set(self.decision.unresolved) - verified)
        verdict = self.report["verdict"]
        if unresolved or merged.conflicts or residual:
            verdict = "partial" if effects or verified else "abstained"
        if self.report.get("first_row_contract_violation") and self.report["verdict"] == "partial" and not effects:
            verdict = "partial"
        self.visibility.close_run()
        return {"verification": {
            "verdict": verdict, "accepted_effects": effects, "residual_cents": residual,
            "unresolved": unresolved, "conflicts": merged.conflicts,
            "findings": [asdict(item) for item in merged.findings],
            "calls": [{"axis": o.assignment.axis, "role": o.assignment.role, "turn": o.assignment.turn,
                       "status": o.result.status.value, "attempts": o.result.attempts} for o in outcomes],
        }}

    def run(self):
        graph = StateGraph(State)
        graph.add_node("route", lambda _state: {})
        graph.add_node("single", self.single)
        graph.add_node("worker", self.worker)
        graph.add_node("join", self.join)
        graph.add_node("recheck", self.recheck)
        graph.add_node("finalize", self.finalize)
        graph.add_edge(START, "route")
        graph.add_conditional_edges("route", self.schedule, ["single", "worker", "finalize"])
        graph.add_edge("single", "join")
        graph.add_edge("worker", "join")
        graph.add_conditional_edges("join", lambda state: "recheck" if state.get("recheck") else "finalize",
                                    ["recheck", "finalize"])
        graph.add_edge("recheck", "finalize")
        graph.add_edge("finalize", END)
        with self.trace.agent_span(agent_name="investigation", operation="investigate",
                                   extra_attributes={"dii.route": self.decision.route, "dii.simulated": True}) as root:
            self.parent = root.span_id
            state = graph.compile().invoke({"outcomes": []}, config={"max_concurrency": 2})
            root.attributes["dii.verdict"] = state["verification"]["verdict"]
            root.attributes["dii.rechecks"] = int(bool(state.get("recheck")))
        return {
            "run_id": self.run_id, "case_id": self.report["case_id"], "mode": "simulated",
            "snapshot_sha256": self.report["input_sha256"]["snapshot"], "decision": asdict(self.decision),
            "rechecks": int(bool(state.get("recheck"))),
            "recheck_trigger": state.get("recheck_trigger"),
            "handoffs": [asdict(state["handoff"])] if state.get("handoff") else [],
            "budget": self.ledger.summary(),
        } | state["verification"]


def investigate(report, mode="auto", *, team_enabled=False, provider=offline_provider, timeout_s=10, max_tokens=4096):
    decision = route_investigation(report, mode, team_enabled=team_enabled)
    run = Investigation(report, decision, provider, timeout_s=timeout_s, max_tokens=max_tokens)
    return run.run(), run.trace
