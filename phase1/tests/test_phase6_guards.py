"""Phase 06 negative & concurrency tests for visibility, budget reservations, JSON parsing & cancellation."""
from __future__ import annotations

import json
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from dii_v1_1_kit.evidence_visibility import (
    EvidenceRecord,
    FindingRecord,
    HandoffPacket,
    TurnVisibilityGuard,
    merge_worker_findings,
)
from dii_v1_1_kit.reservations import (
    BudgetExceededError,
    ModelPricing,
    ReservationLedger,
    TokenReservationRequest,
)
from runtime_guards import (
    CallStatus,
    MalformedFindingError,
    PermanentProviderError,
    PreSendError,
    ProviderResponse,
    RunHistory,
    TransientProviderError,
    guarded_llm_dispatch,
    parse_finding_json,
)


def _pricing() -> ModelPricing:
    return ModelPricing(
        model_id="test-reasoning-2026",
        input_micro_usd_per_1m=2_000_000,         # $2.00 / 1M
        cached_input_micro_usd_per_1m=200_000,    # $0.20 / 1M
        output_micro_usd_per_1m=10_000_000,       # $10.00 / 1M
        reasoning_micro_usd_per_1m=10_000_000,    # $10.00 / 1M
    )


def _valid_finding_json(**overrides) -> str:
    payload = {
        "finding_id": "F1",
        "stage": "main.int_orders_with_store",
        "hypothesis": "Join key changed to store_code",
        "mechanism": "missing_key",
        "evidence_refs": ["E_PIPE_1"],
        "status": "supported",
    }
    payload.update(overrides)
    return json.dumps(payload)


class Phase6Guards(unittest.TestCase):
    def _setup_guard(self) -> TurnVisibilityGuard:
        guard = TurnVisibilityGuard("run_p6")
        guard.register_tool_evidence(
            EvidenceRecord("E_DATA_1", "run_p6", "data_investigator", 1, "q1", "s1")
        )
        guard.register_tool_evidence(
            EvidenceRecord("E_PIPE_1", "run_p6", "pipeline_investigator", 1, "q2", "s1")
        )
        return guard

    def test_wrong_role_unknown_id_and_handoff_rules(self):
        guard = self._setup_guard()

        # Unknown evidence ID rejected
        unknown = FindingRecord("F1", "run_p6", "pipeline_investigator", "s", "h", "m", ("E_MISSING",))
        self.assertEqual(guard.validate_submission(finding=unknown, response_turn=2), (False, "unknown_evidence_ref:E_MISSING"))

        # Wrong role without handoff rejected
        wrong_role = FindingRecord("F2", "run_p6", "pipeline_investigator", "s", "h", "m", ("E_DATA_1",))
        self.assertEqual(
            guard.validate_submission(finding=wrong_role, response_turn=2),
            (False, "invisible_or_same_turn_evidence_ref:E_DATA_1"),
        )

        # Self-handoff and unowned handoff rejected
        with self.assertRaises(ValueError):
            guard.record_handoff(HandoffPacket("hp0", "run_p6", "data_investigator", "data_investigator", ("E_DATA_1",), "q", 2))
        with self.assertRaises(PermissionError):
            guard.record_handoff(HandoffPacket("hp1", "run_p6", "pipeline_investigator", "data_investigator", ("E_DATA_1",), "q", 2))
        with self.assertRaises(PermissionError):
            # Cannot hand off evidence created at turn 1 during turn 1
            guard.record_handoff(HandoffPacket("hp2", "run_p6", "data_investigator", "pipeline_investigator", ("E_DATA_1",), "q", 1))
        with self.assertRaises(ValueError):
            guard.record_handoff(HandoffPacket("hp3", "run_p6", "data_investigator", "pipeline_investigator", (), "q", 2))

        # Same-turn tool call + submission rejected even for owned evidence
        same_turn = FindingRecord("F3", "run_p6", "pipeline_investigator", "s", "h", "m", ("E_PIPE_1",))
        self.assertEqual(
            guard.validate_submission(finding=same_turn, response_turn=2, emitted_tool_calls_in_same_turn=True),
            (False, "same_turn_tool_call_and_submission_rejected"),
        )

        # Explicit handoff at turn 2 unlocks at turn 3, NOT turn 2
        guard.record_handoff(HandoffPacket("hp_ok", "run_p6", "data_investigator", "pipeline_investigator", ("E_DATA_1",), "overlap?", 2))
        self.assertFalse(guard.validate_submission(finding=wrong_role, response_turn=2)[0])
        self.assertTrue(guard.validate_submission(finding=wrong_role, response_turn=3)[0])

    def test_concurrent_parallel_reservations_never_exceed_budget(self):
        # Cost per request = 1000*2 + 1000*10 + 1000*10 = 22,000 micro-USD (3000 tokens).
        # Cap allows EXACTLY 2 concurrent reservations (44,000 <= 50,000 < 66,000).
        ledger = ReservationLedger(
            pricing=_pricing(),
            max_total_micro_usd=50_000,
            max_total_tokens=10_000,
            live_mode=True,
        )
        barrier = threading.Barrier(8)

        def worker(idx: int) -> bool:
            barrier.wait()
            try:
                ledger.reserve(
                    TokenReservationRequest(
                        reservation_id=f"r_{idx}",
                        role=f"worker_{idx}",
                        estimated_input_tokens=1_000,
                        max_output_tokens=1_000,
                        max_reasoning_tokens=1_000,
                    )
                )
                return True
            except BudgetExceededError:
                return False

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(worker, range(8)))

        self.assertEqual(sum(outcomes), 2)
        summary = ledger.summary()
        self.assertEqual(summary["in_flight_reserved_micro_usd"], 44_000)
        self.assertEqual(summary["committed_micro_usd"], 44_000)
        self.assertEqual(summary["remaining_micro_usd"], 6_000)

    def test_unknown_pricing_blocks_live_mode(self):
        with self.assertRaises(ValueError):
            ReservationLedger(pricing=None, max_total_micro_usd=100_000, max_total_tokens=10_000, live_mode=True)

    def test_cached_input_and_reasoning_overflow_accounting(self):
        ledger = ReservationLedger(
            pricing=_pricing(),
            max_total_micro_usd=100_000,
            max_total_tokens=20_000,
            live_mode=True,
        )
        # Max reserve: 2000 uncached ($0.004) + 1000 out ($0.010) + 1000 reasoning ($0.010) = $0.024
        reserved = ledger.reserve(
            TokenReservationRequest("r_cache", "data", estimated_input_tokens=2_000, max_output_tokens=1_000, max_reasoning_tokens=1_000)
        )
        self.assertEqual(reserved, 24_000)

        # Actual: 1000 uncached ($0.002) + 1000 cached ($0.0002) + 500 out ($0.005) + 5000 reasoning ($0.050) = $0.0572
        actual = ledger.settle_success(
            "r_cache",
            uncached_input_tokens=1_000,
            cached_input_tokens=1_000,
            output_tokens=500,
            reasoning_tokens=5_000,
        )
        self.assertEqual(actual, 57_200)
        summary = ledger.summary()
        self.assertEqual(summary["reasoning_overflow_count"], 1)
        self.assertEqual(summary["overage_micro_usd"], 33_200)
        self.assertEqual(summary["committed_micro_usd"], 57_200)
        self.assertEqual(summary["remaining_micro_usd"], 42_800)

        with self.assertRaises(ValueError):
            ledger.reserve(TokenReservationRequest("r_bad", "data", 10, 10))
            ledger.settle_success("r_bad", uncached_input_tokens=-1, output_tokens=1)

    def test_timeout_quarantine_vs_pre_send_release(self):
        ledger = ReservationLedger(pricing=_pricing(), max_total_micro_usd=50_000, max_total_tokens=10_000, live_mode=True)
        guard = self._setup_guard()
        history = RunHistory()

        # Pre-send failure releases budget safely
        r_pre = guarded_llm_dispatch(
            ledger=ledger,
            visibility=guard,
            history=history,
            run_id="run_p6",
            role="pipeline_investigator",
            response_turn=2,
            reservation_id_prefix="pre",
            estimated_input_tokens=1_000,
            max_output_tokens=1_000,
            max_reasoning_tokens=0,
            invoke=lambda: (_ for _ in ()).throw(PreSendError("dns failed")),
            allow_transient_retry=False,
        )
        self.assertEqual(r_pre.status, CallStatus.UNAVAILABLE)
        self.assertEqual(ledger.summary()["committed_micro_usd"], 0)

        # Post-send timeout quarantines budget
        r_to = guarded_llm_dispatch(
            ledger=ledger,
            visibility=guard,
            history=history,
            run_id="run_p6",
            role="pipeline_investigator",
            response_turn=2,
            reservation_id_prefix="to",
            estimated_input_tokens=1_000,
            max_output_tokens=1_000,
            max_reasoning_tokens=1_000,
            invoke=lambda: (_ for _ in ()).throw(TimeoutError("socket timeout")),
            allow_transient_retry=False,
        )
        self.assertEqual(r_to.status, CallStatus.TIMEOUT)
        self.assertEqual(ledger.summary()["uncertain_quarantined_micro_usd"], 22_000)
        self.assertEqual(ledger.summary()["remaining_micro_usd"], 28_000)

    def test_malformed_json_rejections(self):
        bad_payloads = [
            "",
            "{not json",
            "[]",
            '{"finding_id":"F1","finding_id":"F2","stage":"s","hypothesis":"h","mechanism":"m","evidence_refs":["E1"]}',
            '{"finding_id":"F1","stage":"s","hypothesis":"h","mechanism":"m","evidence_refs":["E1"],"extra":1}',
            '{"finding_id":"F1","stage":"s","hypothesis":"h","mechanism":"m","evidence_refs":[]}',
            '{"finding_id":"F1","stage":"s","hypothesis":"h","mechanism":"m","evidence_refs":["E1","E1"]}',
            '{"finding_id":"F1","stage":"s","hypothesis":"h","mechanism":"m","evidence_refs":[123]}',
            '{"finding_id":"F1","stage":"s","hypothesis":"h","mechanism":"m","evidence_refs":["E1"],"status":"guess"}',
            '{"finding_id":"F1","stage":"s","hypothesis":"h","mechanism":"m","evidence_refs":["E1"],"run_id":"other"}',
            '{"finding_id":"F1","stage":"s","hypothesis":"h","mechanism":"m","evidence_refs":["E1"],"role":"wrong"}',
            '{"finding_id":NaN,"stage":"s","hypothesis":"h","mechanism":"m","evidence_refs":["E1"]}',
        ]
        for raw in bad_payloads:
            with self.assertRaises(MalformedFindingError, msg=f"Should reject: {raw}"):
                parse_finding_json(raw, expected_run_id="run_p6", expected_role="pipeline_investigator")

        ledger = ReservationLedger(pricing=_pricing(), max_total_micro_usd=50_000, max_total_tokens=10_000)
        guard = self._setup_guard()
        history = RunHistory()
        res = guarded_llm_dispatch(
            ledger=ledger,
            visibility=guard,
            history=history,
            run_id="run_p6",
            role="pipeline_investigator",
            response_turn=2,
            reservation_id_prefix="badjson",
            estimated_input_tokens=500,
            max_output_tokens=500,
            max_reasoning_tokens=0,
            invoke=lambda: ProviderResponse(raw_json="{broken", uncached_input_tokens=400, output_tokens=50),
        )
        self.assertEqual(res.status, CallStatus.PERMANENT_ERROR)
        self.assertIsNone(res.accepted_finding)
        self.assertIn("malformed_json:", str(res.rejection_reason))

    def test_late_response_after_cancellation_and_deadline_expiry(self):
        ledger = ReservationLedger(pricing=_pricing(), max_total_micro_usd=100_000, max_total_tokens=20_000)
        guard = self._setup_guard()
        history = RunHistory()

        def cancel_mid_flight() -> ProviderResponse:
            ledger.cancel_run()
            guard.close_run()
            return ProviderResponse(
                raw_json=_valid_finding_json(),
                uncached_input_tokens=500,
                output_tokens=200,
                reasoning_tokens=100,
            )

        late_res = guarded_llm_dispatch(
            ledger=ledger,
            visibility=guard,
            history=history,
            run_id="run_p6",
            role="pipeline_investigator",
            response_turn=2,
            reservation_id_prefix="cancel",
            estimated_input_tokens=500,
            max_output_tokens=500,
            max_reasoning_tokens=500,
            invoke=cancel_mid_flight,
        )
        self.assertTrue(late_res.late_arrival)
        self.assertIsNone(late_res.accepted_finding)
        self.assertEqual(len(history.late_responses), 1)
        self.assertGreater(ledger.summary()["late_settled_micro_usd"], 0)

        # Any subsequent dispatch after cancel is blocked
        blocked = guarded_llm_dispatch(
            ledger=ledger,
            visibility=guard,
            history=history,
            run_id="run_p6",
            role="pipeline_investigator",
            response_turn=3,
            reservation_id_prefix="after_cancel",
            estimated_input_tokens=100,
            max_output_tokens=100,
            max_reasoning_tokens=0,
            invoke=lambda: ProviderResponse(raw_json=_valid_finding_json(), uncached_input_tokens=10, output_tokens=10),
        )
        self.assertEqual(blocked.status, CallStatus.UNAVAILABLE)
        self.assertIsNone(blocked.accepted_finding)

        # Deadline expiry while in flight also records late arrival without accepting finding
        ledger2 = ReservationLedger(pricing=_pricing(), max_total_micro_usd=100_000, max_total_tokens=20_000)
        guard2 = self._setup_guard()
        history2 = RunHistory()
        past_deadline = time.monotonic() - 1.0
        exp_res = guarded_llm_dispatch(
            ledger=ledger2,
            visibility=guard2,
            history=history2,
            run_id="run_p6",
            role="pipeline_investigator",
            response_turn=2,
            reservation_id_prefix="deadline",
            estimated_input_tokens=500,
            max_output_tokens=500,
            max_reasoning_tokens=0,
            invoke=lambda: ProviderResponse(raw_json=_valid_finding_json(), uncached_input_tokens=100, output_tokens=50),
            deadline_monotonic=past_deadline,
        )
        self.assertEqual(exp_res.status, CallStatus.TIMEOUT)
        self.assertTrue(exp_res.late_arrival)
        self.assertIsNone(exp_res.accepted_finding)
        self.assertEqual(len(history2.late_responses), 1)

    def test_single_transient_retry_vs_permanent_error(self):
        ledger = ReservationLedger(pricing=_pricing(), max_total_micro_usd=100_000, max_total_tokens=20_000)
        guard = self._setup_guard()
        history = RunHistory()
        calls = {"n": 0}

        def flaky() -> ProviderResponse:
            calls["n"] += 1
            if calls["n"] == 1:
                raise TransientProviderError("503 overloaded")
            return ProviderResponse(
                raw_json=_valid_finding_json(),
                uncached_input_tokens=400,
                output_tokens=150,
            )

        res = guarded_llm_dispatch(
            ledger=ledger,
            visibility=guard,
            history=history,
            run_id="run_p6",
            role="pipeline_investigator",
            response_turn=2,
            reservation_id_prefix="flaky",
            estimated_input_tokens=500,
            max_output_tokens=500,
            max_reasoning_tokens=0,
            invoke=flaky,
            allow_transient_retry=True,
        )
        self.assertEqual(res.status, CallStatus.OK)
        self.assertEqual(res.attempts, 2)
        self.assertIsNotNone(res.accepted_finding)
        # First attempt was quarantined conservatively
        self.assertGreater(ledger.summary()["uncertain_quarantined_micro_usd"], 0)

        # Permanent error must NOT retry
        perm_calls = {"n": 0}

        def perm() -> ProviderResponse:
            perm_calls["n"] += 1
            raise PermanentProviderError("invalid model")

        perm_res = guarded_llm_dispatch(
            ledger=ledger,
            visibility=guard,
            history=history,
            run_id="run_p6",
            role="pipeline_investigator",
            response_turn=2,
            reservation_id_prefix="perm",
            estimated_input_tokens=500,
            max_output_tokens=500,
            max_reasoning_tokens=0,
            invoke=perm,
            allow_transient_retry=True,
        )
        self.assertEqual(perm_res.status, CallStatus.PERMANENT_ERROR)
        self.assertEqual(perm_calls["n"], 1)

        # Merge rejects mutated payload for identical finding_id
        f1 = res.accepted_finding
        f1_mut = FindingRecord(f1.finding_id, f1.run_id, f1.role, f1.stage, "different", f1.mechanism, f1.evidence_refs)
        with self.assertRaises(ValueError):
            merge_worker_findings([f1, f1_mut])


if __name__ == "__main__":
    unittest.main()
