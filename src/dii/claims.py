"""Claims, reports and the evaluator that decides which claims are proven.

Rules (docs/evidence_rules.md). A claim is accepted only if the evidence it cites:
  - exists, executed successfully, and is bound to the report's case, run, snapshot and metric;
  - covers exactly the report's two periods;
  - is of the right kind *for the claimed stage* and yields exactly the claimed amount.
The correct amount alone is never enough. Amounts are integer cents; prose is generated
from accepted claims only.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace

from dii.evidence import Evidence

EXPLAINING = {
    "source_change", "load_loss", "staging_change",
    "pipeline_change", "pipeline_join_change", "join_duplication",
}
CLAIM_TYPES = EXPLAINING | {"insufficient_evidence"}
_SQL_CHANGE_TYPES = {"pipeline_change", "pipeline_join_change"}


@dataclass
class Claim:
    """`amount_cents=None` lets the evaluator compute the amount from the cited evidence.

    Agents submit claims without amounts; the code that checks the claim also does the arithmetic.
    A stated amount must match the computed one exactly.
    """

    claim_type: str
    stage: str
    amount_cents: int | None
    evidence_ids: list[str]
    missing_observation: str | None = None
    compatible_explanations: list[str] = field(default_factory=list)


@dataclass
class Report:
    case_id: str
    run_id: str
    snapshot_sha256: str
    metric: str
    periods: dict  # {"baseline": "YYYY-MM-DD", "current": "YYYY-MM-DD"}
    delta_cents: int
    claims: list[Claim]

    def to_json(self) -> dict:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict) -> "Report":
        return cls(**{**data, "claims": [Claim(**c) for c in data["claims"]]})


@dataclass
class Verdict:
    claim: Claim
    accepted: bool
    reasons: list[str]
    proof: str | None = None  # which acceptance rule was satisfied


@dataclass
class Evaluation:
    report: Report
    verdicts: list[Verdict]
    explained_cents: int
    unexplained_cents: int
    status: str  # fully_explained | partially_explained | unexplained | rejected_report
    report_errors: list[str]

    @property
    def accepted(self) -> list[Verdict]:
        return [v for v in self.verdicts if v.accepted]


class _Reject(Exception):
    pass


def _need(cond: bool, reason: str) -> None:
    if not cond:
        raise _Reject(reason)


def _per_period(evs: list[Evidence], report: Report, kind: str, stage: str | None,
                allow_no_data: bool = False) -> dict[str, Evidence]:
    """Exactly one `kind` evidence per report period, on `stage`; else reject."""
    picked = [e for e in evs if e.kind == kind and (stage is None or e.stage == stage)]
    _need(bool(picked), f"no {kind} evidence" + (f" on stage {stage}" if stage else ""))
    by_period: dict[str, Evidence] = {}
    for e in picked:
        _need(e.period in report.periods.values(), f"{kind} evidence {e.evidence_id} is for period {e.period}, "
              f"not one of the report periods {sorted(report.periods.values())}")
        _need(e.period not in by_period, f"two {kind} evidence records for period {e.period}")
        if not allow_no_data:
            _need(e.status == "ok", f"{kind} evidence {e.evidence_id} has no data: {', '.join(e.missing)}")
        by_period[e.period] = e
    for name, p in report.periods.items():
        _need(p in by_period, f"no {kind} evidence for the {name} period {p}")
    return by_period


def _one(evs: list[Evidence], kind: str, stage: str) -> Evidence:
    """Exactly one period-independent `kind` evidence on `stage`."""
    picked = [e for e in evs if e.kind == kind and e.stage == stage]
    _need(len(picked) == 1, f"need exactly one {kind} evidence on stage {stage}, got {len(picked)}")
    _need(picked[0].status == "ok", f"{kind} evidence {picked[0].evidence_id} has no data")
    return picked[0]


def _amount(claim: Claim, expected: int, how: str) -> None:
    """Check a stated amount, or fill in the computed one. Always the last check of a proof."""
    if claim.amount_cents is None:
        claim.amount_cents = expected
        return
    _need(claim.amount_cents == expected,
          f"amount {claim.amount_cents} != {expected} ({how})")


# -- one function per claim type; each returns the name of the satisfied proof -------------------


def _source_change(claim: Claim, evs: list[Evidence], r: Report, *, tolerance_bps: int = 0) -> str:
    _need(claim.stage == "source", "source_change must be on stage 'source'")
    has_raw_load = any(e.kind == "raw_load_totals" for e in evs)
    st = (
        _per_period(evs, r, "raw_load_totals", "loaded")
        if has_raw_load
        else _per_period(evs, r, "source_totals", "source")
    )
    b, c = st[r.periods["baseline"]].result, st[r.periods["current"]].result
    # Calibration: in at least one period the control total equals the loaded/raw total (exact),
    # or falls within an explicitly configured late-arriving drift tolerance in basis points.
    exact = b["gap_cents"] == 0 or c["gap_cents"] == 0
    if not exact:
        within_tol = tolerance_bps > 0 and any(
            abs(p["gap_cents"]) * 10_000 <= tolerance_bps * max(abs(p["control_cents"]), 1)
            for p in (b, c)
        )
        _need(
            within_tol,
            "source and load disagree in both periods: the control total cannot be calibrated against the load",
        )
        _amount(claim, c["control_cents"] - b["control_cents"], "control(current) - control(baseline)")
        return "drift_bounded_source_totals"
    _amount(claim, c["control_cents"] - b["control_cents"], "control(current) - control(baseline)")
    return "independent_source_totals"


def _load_loss(claim: Claim, evs: list[Evidence], r: Report) -> str:
    _need(claim.stage == "loaded", "load_loss must be on stage 'loaded'")
    if any(e.kind == "raw_load_totals" for e in evs):
        st = _per_period(evs, r, "raw_load_totals", "loaded")
        gaps = {p: e.result["gap_cents"] for p, e in st.items()}
        _amount(claim, -(gaps[r.periods["current"]] - gaps[r.periods["baseline"]]), "change in source-raw load gap")
        return "raw_source_load_gap"
    # Legacy source_totals compares source_control against stg_orders (POST-staging), so by itself it cannot
    # distinguish ingestion load_loss from a staging SQL bug. It is only valid when paired with
    # staging_reconciliation proving raw.orders and stg_orders agree across both periods.
    st = _per_period(evs, r, "source_totals", "source")
    sr = _per_period(evs, r, "staging_reconciliation", None)
    stg_effect = sr[r.periods["current"]].result["effect_cents"] - sr[r.periods["baseline"]].result["effect_cents"]
    _need(
        stg_effect == 0,
        "staging_reconciliation shows raw.orders != stg_orders: use raw_load_totals to prove ingestion load_loss "
        "separately from staging_change",
    )
    gaps = {p: e.result["gap_cents"] for p, e in st.items()}
    _amount(claim, -(gaps[r.periods["current"]] - gaps[r.periods["baseline"]]), "change in source-load gap")
    return "source_load_gap_reconciled"


def _staging_change(claim: Claim, evs: list[Evidence], r: Report) -> str:
    _need(claim.stage == "stg_orders", "staging_change must be on stage 'stg_orders'")
    sr = _per_period(evs, r, "staging_reconciliation", "stg_orders")
    effect = sr[r.periods["current"]].result["effect_cents"] - sr[r.periods["baseline"]].result["effect_cents"]
    _need(effect != 0, "raw.orders and main.stg_orders agree in both periods")
    _amount(claim, effect, "staging effect(current) - staging effect(baseline)")
    return "raw_vs_staging_reconciliation"


def _version_effect(claim: Claim, evs: list[Evidence], r: Report) -> int:
    vc = _per_period(evs, r, "version_comparison", claim.stage)
    effect = vc[r.periods["current"]].result["effect_cents"] - vc[r.periods["baseline"]].result["effect_cents"]
    _need(effect != 0, f"before and after SQL of {claim.stage} agree on the same data")
    _amount(claim, effect, "version effect(current) - version effect(baseline), same data")
    return effect


def _pipeline_change(claim: Claim, evs: list[Evidence], r: Report) -> str:
    _version_effect(claim, evs, r)
    return "version_isolation"


def _pipeline_key_isolated(claim: Claim, evs: list[Evidence], r: Report) -> str:
    diff = _one(evs, "model_diff", claim.stage)
    _need(diff.result["join_only"], f"the SQL diff of {claim.stage} is not limited to the join condition")
    _version_effect(claim, evs, r)
    return "isolated_join_key_change"


def _pipeline_dropped(claim: Claim, evs: list[Evidence], r: Report) -> str:
    ji = _per_period(evs, r, "join_inspection", claim.stage)
    cur = ji[r.periods["current"]].result
    keys = cur["kept_by_key_cents"]
    dropped_cents = cur["dropped_cents"]
    _need(dropped_cents != 0 and cur.get("dropped_count", 1) > 0,
          f"no records dropped in {claim.stage} on {r.periods['current']}")
    _need(any(abs(v) == abs(dropped_cents) for v in keys.values()),
          "no candidate key would have kept all dropped records")
    _need(any(abs(v) < abs(dropped_cents) for v in keys.values()),
          "no candidate key explains why the records were dropped")
    effect = -(dropped_cents - ji[r.periods["baseline"]].result["dropped_cents"])
    _amount(claim, effect, "-(dropped(current) - dropped(baseline))")
    return "identified_dropped_records"


def _pipeline_join_change(claim: Claim, evs: list[Evidence], r: Report) -> str:
    """Two independent valid proofs; either one is enough."""
    failures = []
    for proof in (_pipeline_key_isolated, _pipeline_dropped):
        try:
            return proof(claim, evs, r)
        except _Reject as e:
            failures.append(str(e))
    raise _Reject("; ".join(failures))


def _join_duplication(claim: Claim, evs: list[Evidence], r: Report) -> str:
    """Rows multiplied by a JOIN (fan-out), proven by inspect_join in both periods; no deployment needed."""
    ji = _per_period(evs, r, "join_inspection", claim.stage)
    dup = {p: e.result["duplicated_cents"] for p, e in ji.items()}
    effect = dup[r.periods["current"]] - dup[r.periods["baseline"]]
    _need(effect != 0, f"{claim.stage} duplicates the same value in both periods")
    _amount(claim, effect, "duplicated(current) - duplicated(baseline)")
    return "identified_duplicated_records"


def _insufficient(claim: Claim, evs: list[Evidence], r: Report) -> str:
    _need(bool(claim.missing_observation), "insufficient_evidence must name the missing observation")
    _need(len(claim.compatible_explanations) >= 2, "must list the explanations that remain compatible")
    if claim.stage == "loaded":
        st = _per_period(evs, r, "source_totals", "source", allow_no_data=True)
        _need(any(e.status == "no_data" and claim.missing_observation in e.missing for e in st.values()),
              "the named observation is not actually missing")
        loaded = {p: e.result["loaded_cents"] for p, e in st.items()}
        _amount(claim, loaded[r.periods["current"]] - loaded[r.periods["baseline"]], "loaded(current) - loaded(baseline)")
        return "named_missing_observation"
    missing_evs = [e for e in evs if e.status == "no_data" and claim.missing_observation in e.missing]
    _need(bool(missing_evs), "the named observation is not actually missing")
    _need(all(e.stage in (claim.stage, "all") for e in missing_evs),
          f"missing evidence does not belong to stage {claim.stage}")
    _amount(claim, claim.amount_cents if claim.amount_cents is not None else 0, "unexplained missing observation")
    return "named_missing_observation"


RULES = {
    "source_change": _source_change,
    "load_loss": _load_loss,
    "staging_change": _staging_change,
    "pipeline_change": _pipeline_change,
    "pipeline_join_change": _pipeline_join_change,
    "join_duplication": _join_duplication,
    "insufficient_evidence": _insufficient,
}


def _check_binding(report: Report, case: dict, snapshot_sha256: str) -> list[str]:
    alert = case["alert"]
    errors = []
    expected = {
        "case_id": case["case_id"],
        "run_id": case["run"]["invocation_id"],
        "snapshot_sha256": snapshot_sha256,
        "metric": alert["metric"],
        "periods": {"baseline": alert["baseline_period"], "current": alert["current_period"]},
        "delta_cents": alert["delta_cents"],
    }
    for k, v in expected.items():
        if getattr(report, k) != v:
            errors.append(f"report {k}={getattr(report, k)!r} does not match the case ({v!r})")
    return errors


def evaluate(
    report: Report,
    evidence: dict[str, Evidence],
    case: dict,
    snapshot_sha256: str,
    *,
    calibration_tolerance_bps: int = 0,
) -> Evaluation:
    report_errors = _check_binding(report, case, snapshot_sha256)
    verdicts: list[Verdict] = []
    accepted_keys: set[tuple[str, str]] = set()
    sql_change_stages: set[str] = set()
    dup_positive_stages: set[str] = set()
    sql_positive_stages: set[str] = set()

    for raw_claim in report.claims:
        claim = replace(raw_claim, evidence_ids=list(raw_claim.evidence_ids),
                        compatible_explanations=list(raw_claim.compatible_explanations))
        try:
            _need(not report_errors, "report is not bound to this case/run/snapshot/metric/periods")
            _need(claim.claim_type in CLAIM_TYPES, f"unknown claim_type {claim.claim_type}")
            _need(bool(claim.evidence_ids), "no evidence_ids")
            evs = []
            for eid in claim.evidence_ids:
                _need(eid in evidence, f"evidence {eid} does not exist")
                e = evidence[eid]
                _need(e.status != "error", f"evidence {eid} failed: {e.error}")
                for attr in ("case_id", "run_id", "snapshot_sha256", "metric"):
                    _need(getattr(e, attr) == getattr(report, attr),
                          f"evidence {eid} has {attr}={getattr(e, attr)!r}, report has {getattr(report, attr)!r}")
                evs.append(e)
            if claim.claim_type == "source_change":
                proof = _source_change(claim, evs, report, tolerance_bps=calibration_tolerance_bps)
            else:
                proof = RULES[claim.claim_type](claim, evs, report)
            if claim.claim_type in EXPLAINING:
                _need(claim.amount_cents != 0,
                      f"{claim.claim_type} on {claim.stage} explains 0: a ruled-out cause is not a claim "
                      "(mention it in the notes)")
                key = (claim.claim_type, claim.stage)
                _need(key not in accepted_keys,
                      f"double count: {claim.claim_type} on stage {claim.stage} is already accepted")
                if claim.claim_type in _SQL_CHANGE_TYPES:
                    _need(claim.stage not in sql_change_stages,
                          f"double count: stage {claim.stage} already has an accepted SQL change claim")
                    _need(not (claim.amount_cents is not None and claim.amount_cents > 0
                               and claim.stage in dup_positive_stages),
                          f"double count: positive {claim.claim_type} on {claim.stage} may overlap with join_duplication")
                    sql_change_stages.add(claim.stage)
                    if claim.amount_cents is not None and claim.amount_cents > 0:
                        sql_positive_stages.add(claim.stage)
                elif claim.claim_type == "join_duplication" and claim.amount_cents is not None and claim.amount_cents > 0:
                    _need(claim.stage not in sql_positive_stages,
                          f"double count: join_duplication on {claim.stage} may overlap with positive SQL change")
                    dup_positive_stages.add(claim.stage)
                accepted_keys.add(key)
            verdicts.append(Verdict(claim, True, [], proof))
        except _Reject as e:
            verdicts.append(Verdict(replace(raw_claim, evidence_ids=list(raw_claim.evidence_ids),
                                            compatible_explanations=list(raw_claim.compatible_explanations)),
                                    False, [str(e)]))

    explained = sum(v.claim.amount_cents for v in verdicts if v.accepted and v.claim.claim_type in EXPLAINING)
    unexplained = report.delta_cents - explained
    if report_errors:
        status = "rejected_report"
    elif unexplained == 0 and explained != 0:
        status = "fully_explained"
    elif explained != 0:
        status = "partially_explained"
    else:
        status = "unexplained"
    return Evaluation(report, verdicts, explained, unexplained, status, report_errors)


# -- prose, generated from accepted claims only -----------------------------------------------


def eur(cents: int, signed: bool = True) -> str:
    sign = "-" if cents < 0 else ("+" if signed and cents > 0 else "")
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}€{whole:,}".replace(",", ".") + f",{frac:02d}"


def _date(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{d}/{m}/{y}"


TEMPLATES = {
    "pipeline_join_change": "{amount} από αλλαγή του κλειδιού JOIN στο {stage} (pipeline).",
    "pipeline_change": "{amount} από αλλαγή του SQL στο {stage} (pipeline).",
    "source_change": "{amount} ήδη στην πηγή, επιβεβαιωμένο από ανεξάρτητο σύνολο ελέγχου. "
                     "Ο εμπορικός λόγος είναι ξεχωριστό ερώτημα.",
    "load_loss": "{amount} χάθηκαν στη φόρτωση (πηγή != φορτωμένα).",
    "staging_change": "{amount} από σφάλμα μετασχηματισμού στο {stage} (raw.orders != stg_orders).",
    "join_duplication": "{amount} από εγγραφές που διπλασίασε το JOIN στο {stage} (pipeline).",
}


def render(ev: Evaluation, alert: dict) -> str:
    r = ev.report
    lines = [
        f"{r.metric}: {eur(alert['baseline_cents'], False)} ({_date(r.periods['baseline'])}) -> "
        f"{eur(alert['observed_cents'], False)} ({_date(r.periods['current'])}), "
        f"διαφορά {eur(r.delta_cents)}."
    ]
    if ev.report_errors:
        return "\n".join(lines + ["Η αναφορά απορρίφθηκε: δεν αντιστοιχεί σε αυτό το run/snapshot."])
    for v in ev.accepted:
        c = v.claim
        if c.claim_type in TEMPLATES:
            lines.append("- " + TEMPLATES[c.claim_type].format(amount=eur(c.amount_cents), stage=c.stage)
                         + f" [{', '.join(c.evidence_ids)}]")
    lines.append(f"Ανεξήγητο υπόλοιπο: {eur(ev.unexplained_cents)}.")
    for v in ev.accepted:
        c = v.claim
        if c.claim_type == "insufficient_evidence":
            lines.append(
                f"- {eur(c.amount_cents)} υπάρχουν ήδη στις φορτωμένες παραγγελίες, αλλά λείπει το "
                f"{c.missing_observation}. Παραμένουν συμβατά: {', '.join(c.compatible_explanations)}."
            )
    rejected = len(ev.verdicts) - len(ev.accepted)
    if rejected == 1:
        lines.append("(1 ισχυρισμός απορρίφθηκε από τον αξιολογητή και δεν περιλαμβάνεται.)")
    elif rejected:
        lines.append(f"({rejected} ισχυρισμοί απορρίφθηκαν από τον αξιολογητή και δεν περιλαμβάνονται.)")
    return "\n".join(lines)
