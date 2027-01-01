"""Phase D tests (D1-D5): pre-analysis router, opaque structural key inspection,
provenance & ablation guards, API/MCP parity, and MCP 2026-07-28 discovery.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import mcp_server
import runtime_agent
from bundle_registry import register_bundle, run_registered_bundle
from key_inspector import ProvenanceLedger, inspect_key_structure
from projects.jaffle_orders.builder import build_jaffle_bundle
from routing import POLICY_VERSION, RoutingMetadata, decide_route


class PhaseDRouterTests(unittest.TestCase):
    def test_auto_selects_rules_single_team_and_abstain(self):
        # Deterministic complete -> rules (0 provider calls)
        d_rules = decide_route(
            "auto",
            RoutingMetadata(
                control_available=True,
                source_changed=True,
                has_row_anomaly=True,
                deterministic_complete=True,
                requires_discovery=False,
            ),
        )
        self.assertEqual(d_rules.executed_route, "rules")
        self.assertEqual(d_rules.policy_version, POLICY_VERSION)
        self.assertFalse(d_rules.downgraded)

        # Single open hypothesis (row anomaly without source change) -> single
        d_single = decide_route(
            "auto",
            RoutingMetadata(
                control_available=True,
                source_changed=False,
                has_row_anomaly=True,
                deterministic_complete=False,
                requires_discovery=False,
            ),
        )
        self.assertEqual(d_single.executed_route, "single")

        # Equal-total offsetting error still triggers verification (never assumes clean!)
        d_offset = decide_route(
            "auto",
            RoutingMetadata(
                control_available=True,
                source_changed=False,
                has_row_anomaly=False,
                deterministic_complete=True,
                requires_discovery=False,
                equal_total_unverified=True,
            ),
        )
        self.assertEqual(d_offset.executed_route, "single")

        # Independent source & pipeline discovery with sufficient budget -> team
        d_team = decide_route(
            "auto",
            RoutingMetadata(
                control_available=True,
                source_changed=True,
                has_row_anomaly=True,
                deterministic_complete=False,
                requires_discovery=True,
                budget_micro_usd=60_000,
            ),
        )
        self.assertEqual(d_team.executed_route, "team")

        # Missing required evidence -> abstain
        d_abstain = decide_route(
            "auto",
            RoutingMetadata(
                control_available=False,
                source_changed=None,
                has_row_anomaly=True,
                deterministic_complete=False,
                requires_discovery=True,
                missing_required_evidence=("staged_rows",),
            ),
        )
        self.assertEqual(d_abstain.executed_route, "abstain")
        self.assertIn("staged_rows", d_abstain.reason)

    def test_explicit_route_never_downgrades_silently(self):
        decision = decide_route(
            "team",
            RoutingMetadata(
                control_available=True,
                source_changed=True,
                has_row_anomaly=True,
                deterministic_complete=False,
                requires_discovery=True,
                budget_micro_usd=10_000,
            ),
        )
        self.assertEqual(decision.requested_route, "team")
        self.assertEqual(decision.executed_route, "abstain")
        self.assertEqual(decision.reason, "insufficient_budget_for_team")
        self.assertFalse(decision.downgraded)


class PhaseDOpaqueAndProvenanceTests(unittest.TestCase):
    def test_opaque_key_inspector_detects_structural_issues_without_leaking_pii(self):
        rows = [
            ["alice@example.com", "north", 100],
            ["Alice@example.com ", "north", 100],
            ["caf\u00e9", "north", 50],
            ["cafe\u0301", "north", 50],
            [None, "south", 25],
            ["dup", "east", 10],
            ["dup", "east", 10],
            [7, "west", 15],
            ["7", "west", 15],
        ]
        result = inspect_key_structure(rows, run_id="run_d4", key_width=2)
        raw_json = json.dumps(result)
        for pii in ("alice@example.com", "Alice@example.com", "caf\u00e9", "east", "west"):
            self.assertNotIn(pii, raw_json)
        self.assertEqual(result["summary"]["null_keys"], 1)
        self.assertEqual(result["summary"]["whitespace_keys"], 1)
        self.assertGreaterEqual(result["summary"]["colliding_keys"], 4)
        self.assertEqual(result["summary"]["nfc_normalization_needed"], 1)
        self.assertEqual(result["summary"]["duplicate_exact_keys"], 1)

    def test_provenance_ablation_blocks_unshared_claims_and_caps_recheck(self):
        # Normal handoff enabled -> grounded claim passes
        ledger = ProvenanceLedger(snapshot_hash="snap-1", max_rechecks=1, handoff_enabled=True)
        ledger.record_evidence(evidence_id="ev_staged", tool="staged_rows", role="data", turn=1)
        ledger.record_evidence(evidence_id="ev_pub", tool="published_rows", role="pipeline", turn=1)
        ledger.record_handoff(
            from_role="data", to_role="pipeline", purpose="reconcile_rows", scoped_ids=["ev_staged"], turn=2
        )
        ok, reason = ledger.verify_claim(
            role="pipeline",
            claim_turn=3,
            cited_evidence_ids=["ev_staged", "ev_pub"],
            required_evidence_ids=["ev_staged", "ev_pub"],
        )
        self.assertTrue(ok, reason)

        # Ablation: handoff disabled -> cross-role evidence cannot be cited!
        ablated = ProvenanceLedger(snapshot_hash="snap-1", max_rechecks=1, handoff_enabled=False)
        ablated.record_evidence(evidence_id="ev_staged", tool="staged_rows", role="data", turn=1)
        ablated.record_evidence(evidence_id="ev_pub", tool="published_rows", role="pipeline", turn=1)
        with self.assertRaises(PermissionError):
            ablated.record_handoff(
                from_role="data", to_role="pipeline", purpose="reconcile_rows", scoped_ids=["ev_staged"], turn=2
            )
        ok, reason = ablated.verify_claim(
            role="pipeline",
            claim_turn=2,
            cited_evidence_ids=["ev_staged", "ev_pub"],
            required_evidence_ids=["ev_staged", "ev_pub"],
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "unshared_cross_role_evidence:ev_staged")

        # Same-turn citation rejected.
        ok, reason = ablated.verify_claim(
            role="pipeline",
            claim_turn=1,
            cited_evidence_ids=["ev_pub"],
            required_evidence_ids=["ev_pub"],
        )
        self.assertFalse(ok)
        self.assertEqual(reason, "same_turn_citation:ev_pub")

        # Recheck cap enforced strictly (max 1).
        self.assertTrue(ledger.request_recheck("offsetting_zero_sum"))
        self.assertFalse(ledger.request_recheck("second_attempt_must_abstain"))


class PhaseDMcpAndParityTests(unittest.TestCase):
    def test_mcp_2026_07_28_discover_and_runtime_decoupled_parity(self):
        self.assertIn("control", runtime_agent.READS)
        disc = mcp_server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "server/discover"})
        self.assertIn("2026-07-28", disc["result"]["supportedProtocolVersions"])
        self.assertFalse(disc["result"]["_meta"]["dii.paid_calls_enabled"])

        # Parity between offline bundle runner and MCP investigate_incident on `jaffle_orders`.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg = root / "registry.json"
            bundle = build_jaffle_bundle(root / "j", scenario="dropped_rows")
            register_bundle(bundle, registry_path=reg, confirm=True)
            direct = run_registered_bundle("jaffle_orders", registry_path=reg)
            with patch.dict(os.environ, {"DII_REGISTRY_PATH": str(reg)}):
                mcp_reply = mcp_server.handle_request({
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "investigate_incident",
                        "arguments": {"project_id": "jaffle_orders", "route": "rules"},
                    },
                })
            mcp_data = json.loads(mcp_reply["result"]["content"][0]["text"])
            self.assertEqual(mcp_data["verdict"], direct["verdict"])
            self.assertEqual(mcp_data["observed_delta_cents"], direct["observed_delta_cents"])
            self.assertEqual(mcp_data["accepted_effects"], direct["effects"])
            self.assertEqual(mcp_data["affected_keys_count"], direct["affected_keys_count"])


if __name__ == "__main__":
    unittest.main()
