"""Acceptance checks for the rule-first and LangGraph investigation paths."""
import json
import time
import unittest
from collections import Counter
from threading import Barrier, Event

from contract_attribution import PROJECT, REPO, analyze
from investigation import investigate, offline_provider
from runtime_guards import ProviderResponse
from service_worker import verify_report


class InvestigationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        lock = json.loads((PROJECT / "projects/case_004.lock.json").read_text())
        cls.incident = analyze(REPO / "demo/case_004", PROJECT / "projects/shop.json",
                               REPO / "dbt_project/models/fct_daily_revenue.sql", lock)

    def test_rule_first_resolved_cases_skip_the_provider(self):
        def provider(_request):
            self.fail("A rule-only run must not invoke a worker")
        rules, _ = investigate(self.incident, "rules", provider=provider)
        self.assertEqual(rules["accepted_effects"], self.incident["effects"])
        simple = self.incident | {"effects": [{"kind": "source_change", "cents": -700_000}],
                                  "observed_delta_cents": -700_000, "affected_keys_count": 0, "row_diff": []}
        automatic, _ = investigate(simple, provider=provider)
        self.assertEqual(automatic["decision"]["route"], "rules")
        self.assertEqual(automatic["calls"], [])

    def test_single_and_parallel_team_reconcile_the_same_incident(self):
        barrier = Barrier(2)
        evidence_seen = {}

        def provider(request):
            task = request.assignment
            evidence_seen[task.role, task.turn] = set(request.evidence)
            if task.turn == 1:
                barrier.wait(timeout=2)
            return offline_provider(request)

        single, _ = investigate(self.incident, "single")
        team, trace = investigate(self.incident, "team", provider=provider)
        self.assertEqual(single["snapshot_sha256"], team["snapshot_sha256"])
        self.assertEqual(single["accepted_effects"], team["accepted_effects"])
        self.assertEqual(single["residual_cents"], team["residual_cents"])
        self.assertEqual(team["verdict"], "complete")
        self.assertEqual(team["rechecks"], 1)
        self.assertEqual(team["recheck_trigger"], "pipeline:pipeline:1")
        self.assertEqual(evidence_seen, {
            ("data", 1): {"source_control"}, ("pipeline", 1): {"version_comparison"},
            ("pipeline", 3): {"version_comparison", "affected_keys", "source_control"},
        })
        self.assertEqual(len(team["handoffs"]), 1)
        self.assertEqual(team["handoffs"][0]["shared_evidence_ids"], ("source_control",))
        self.assertEqual(Counter(call["role"] for call in single["calls"]), {"single": 2})
        self.assertEqual(Counter(call["role"] for call in team["calls"]), {"data": 1, "pipeline": 2})
        spans = trace.otlp_payload()["resourceSpans"][0]["scopeSpans"][0]["spans"]
        root, = [span for span in spans if "parentSpanId" not in span]
        children = [span for span in spans if span["name"] in {"invoke_agent data", "invoke_agent pipeline"}]
        self.assertEqual(len(children), 3)
        self.assertEqual({span["parentSpanId"] for span in children}, {root["spanId"]})
        self.assertEqual({span["traceId"] for span in spans}, {root["traceId"]})
        self.assertTrue(all(int(span["startTimeUnixNano"]) <= int(span["endTimeUnixNano"]) for span in spans))

    def test_timeout_keeps_other_workers_verified_results(self):
        for unavailable, remaining, residual in (
            ("pipeline", "source_change", -1_100_000), ("data", "pipeline_version_effect", -700_000),
        ):
            with self.subTest(unavailable=unavailable):
                def provider(request, unavailable=unavailable):
                    if request.assignment.role == unavailable:
                        raise TimeoutError("simulated failure")
                    return offline_provider(request)
                result, trace = investigate(self.incident, "team", provider=provider)
                self.assertEqual(result["verdict"], "partial")
                self.assertEqual(result["residual_cents"], residual)
                self.assertEqual([effect["kind"] for effect in result["accepted_effects"]], [remaining])
                self.assertEqual(result["unresolved"], [unavailable])
                self.assertFalse(result["handoffs"])
                self.assertTrue(any(span.status == "ERROR" for span in trace.spans()))

    def test_hung_worker_cannot_block_pipeline_recheck_or_edit_report(self):
        release = Event()

        def provider(request):
            if request.assignment.role == "data":
                release.wait(timeout=5)
            return offline_provider(request)

        try:
            now = time.monotonic()
            result, _ = investigate(self.incident, "team", timeout_s=0.8, provider=provider)
            self.assertLess(time.monotonic() - now, 3)
            self.assertEqual(result["verdict"], "partial")
            self.assertEqual(result["rechecks"], 1)
            self.assertEqual(result["residual_cents"], -700_000)
        finally:
            release.set()

    def test_rejects_cross_worker_reference_before_handoff(self):
        def provider(request):
            response = offline_provider(request)
            if request.assignment.role == "pipeline" and request.assignment.turn == 1:
                impersonation = json.loads(response.raw_json)
                impersonation["evidence_refs"].append("source_control")
                return ProviderResponse(json.dumps(impersonation), 0, 0)
            return response

        result, _ = investigate(self.incident, "team", provider=provider)
        self.assertEqual(result["verdict"], "partial")
        self.assertEqual(result["rechecks"], 0)
        self.assertEqual(result["residual_cents"], -1_100_000)
        self.assertIn("PERMANENT_ERROR", {call["status"] for call in result["calls"]})

    def test_adaptive_team_routing_is_explicit(self):
        single, _ = investigate(self.incident)
        team, _ = investigate(self.incident, team_enabled=True)
        self.assertEqual(single["decision"]["route"], "single")
        self.assertEqual(team["decision"]["route"], "team")

    def test_single_cannot_cite_hidden_pipeline_reference_during_data_task(self):
        def provider(request):
            raw = json.loads(offline_provider(request).raw_json)
            if request.assignment.axis == "data":
                raw["evidence_refs"].append("affected_keys")
            return ProviderResponse(json.dumps(raw), 0, 0)
        report, _ = investigate(self.incident, "single", provider=provider)
        self.assertEqual(report["verdict"], "partial")
        self.assertEqual(report["unresolved"], ["data"])
        self.assertEqual(report["residual_cents"], -700000)

    def test_rows_must_explain_matrix_even_when_references_exist(self):
        incident = dict(self.incident, row_diff=self.incident["row_diff"][:-1])
        for mode in ("single", "team"):
            result, _ = investigate(incident, mode)
            self.assertEqual(result["unresolved"], ["pipeline"])
            self.assertEqual(result["residual_cents"], -1100000)

    def test_equal_source_is_a_refutation_not_a_positive_finding(self):
        only_code = dict(self.incident, source_control_cents=(9300000,9300000),
                         effects=[{"kind":"pipeline_version_effect","cents":-1100000}],
                         observed_delta_cents=-1100000)
        result, _ = investigate(only_code, "team")
        self.assertEqual(result["verdict"], "complete")
        data, = [f for f in result["findings"] if f["role"] == "data"]
        self.assertEqual(data["status"], "refuted")

    def test_same_total_does_not_authorize_swapped_causes_or_other_run(self):
        report, _ = investigate(self.incident, "rules")
        effects = report["accepted_effects"]
        swapped = [dict(e, cents=effects[1-i]["cents"]) for i,e in enumerate(effects)]
        for changes in ({"accepted_effects":swapped}, {"run_id":"other"},
                        {"accepted_effects":[],"residual_cents":-1800000}):
            with self.assertRaises(ValueError):
                verify_report(report | changes, self.incident, report["run_id"])
