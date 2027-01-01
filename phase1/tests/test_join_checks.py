import unittest
from types import SimpleNamespace
from unittest.mock import patch

import duckdb

from join_checks import check_model_join
from remediation import remediate

SPEC = SimpleNamespace(
    model_inputs=("main.inputs", "main.lookup"),
    expected_relation="main.inputs",
    business_key=("tenant", "id"),
)
SQL = "SELECT l.tenant, l.id FROM main.inputs l {join} main.lookup r ON {condition}"
COMPOSITE = '(r."id" = l."id") AND (l."tenant" = r."tenant")'


class JoinChecks(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(duckdb.connect())
        self.db.execute("""
            CREATE TABLE inputs(tenant VARCHAR, id INTEGER);
            INSERT INTO inputs VALUES ('a', 1), ('a', 2), ('b', 1), ('a', NULL);
            CREATE TABLE lookup(tenant VARCHAR, id INTEGER);
            INSERT INTO lookup VALUES ('a', 1), ('a', 1), ('b', 1), ('a', NULL);
        """)

    def proof(self, join="INNER JOIN", condition=COMPOSITE, suffix=""):
        return check_model_join(
            self.db, SQL.format(join=join, condition=condition) + suffix, SPEC
        )

    def test_composite_inner_counts_fanout_and_loss_separately(self):
        proof = self.proof()
        self.assertEqual(proof["status"], "refuted_fanout_and_row_loss")
        self.assertFalse(proof["safe"])
        self.assertEqual((proof["input_rows"], proof["output_rows"]), (4, 3))
        self.assertEqual((proof["extra_rows"], proof["lost_rows"]), (1, 2))
        self.assertEqual((proof["fanout_keys"], proof["loss_keys"]), (1, 2))
        self.assertEqual(
            (proof["left_null_key_rows"], proof["right_null_key_rows"]), (1, 1)
        )

    def test_equal_output_totals_still_refute_join(self):
        self.db.execute("DELETE FROM inputs WHERE id IS NULL")
        proof = self.proof()
        self.assertEqual(proof["input_rows"], proof["output_rows"])
        self.assertEqual((proof["extra_rows"], proof["lost_rows"]), (1, 1))
        self.assertFalse(proof["safe"])

    def test_left_join_preserves_unmatched_rows_and_detects_fanout(self):
        proof = self.proof("LEFT OUTER JOIN")
        self.assertEqual((proof["extra_rows"], proof["lost_rows"]), (1, 0))
        self.assertEqual(proof["unmatched_left_rows"], 2)
        self.db.execute("DELETE FROM lookup WHERE tenant = 'a' AND id = 1")
        self.assertTrue(self.proof("LEFT JOIN")["safe"])
        proof = self.proof()
        self.assertEqual(proof["status"], "refuted_row_loss")
        self.assertEqual(proof["lost_rows"], 3)

    def test_unsupported_joins_abstain_without_running_diagnostics_query(self):
        unsupported = [
            SQL.format(join="RIGHT JOIN", condition=COMPOSITE),
            SQL.format(join="JOIN", condition="l.id = r.id OR l.tenant = r.tenant"),
            SQL.format(join="JOIN", condition="l.id = r.id AND r.id > 0"),
            SQL.format(join="JOIN", condition="l.id = l.id"),
            SQL.format(join="JOIN", condition="id = r.id"),
            SQL.format(join="JOIN", condition="CAST(l.id AS VARCHAR) = r.tenant"),
            SQL.format(join="LEFT JOIN", condition=COMPOSITE) + " WHERE r.id > 0",
            SQL.format(join="JOIN", condition=COMPOSITE)
            + " JOIN main.lookup z ON z.id = l.id",
            SQL.format(join="JOIN", condition=COMPOSITE).replace(
                "l.id FROM", "r.id FROM"
            ),
        ]
        for sql in unsupported:
            with self.subTest(sql=sql):
                result = check_model_join(None, sql, SPEC)
                self.assertEqual(result["status"], "unknown")
                self.assertFalse(result["safe"])
                self.assertNotIn("lost_rows", result)

    def test_unknown_column_abstains(self):
        proof = self.proof(condition="l.missing = r.id")
        self.assertEqual(proof["status"], "unknown")

    def test_remediation_stops_when_candidate_cannot_be_verified(self):
        with (
            patch("remediation.check_model_join", return_value={"safe": False}),
            patch("remediation.locked_replay") as replay,
        ):
            result = remediate("shop")
            self.assertEqual(result["validation_state"], "manual_review")
            self.assertEqual(result["reason"], "candidate_join_not_verified")
            self.assertNotIn("sql_diff", result)
            replay.assert_not_called()
