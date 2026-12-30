"""Integration and rejection checks for the trusted shop demo only."""
import unittest
from dataclasses import replace

from dbt_regression import verify_case
from dii_v1_1_kit import verify_patch_is_join_only
from dii_v1_1_kit.attribution import EffectClaim, verify_incident_claims
from shop_replay import MODEL, replay_shop


class ShopReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proof, cls.delta, cls.old, cls.new = replay_shop()
        cls.keys = cls.proof.affected_keys
        cls.pipe = EffectClaim("p","pipeline_join_change",MODEL,-1100000,("version","rows"),cls.keys)
        cls.source = EffectClaim("s","source_change","source",-700000,("source",))

    def check_claims(self, claims, proof):
        return verify_incident_claims(
            alert_observed_delta_cents=self.delta, replayed_observed_delta_cents=self.delta,
            claims=claims, approved_evidence_ids={"source","rows","version"},
            has_independent_source_control=True, failing_key_count_from_row_diff=60,
            proof=proof, has_declared_contract=True)

    def test_correct_split(self):
        self.assertEqual(len(self.keys),60)
        result = self.check_claims([self.source,self.pipe],self.proof)
        self.assertEqual(result.verdict,"complete")
        self.assertTrue(result.eligible_for_draft_pr)

    def test_wrong_amount_even_when_total_matches(self):
        for keys in (self.keys, frozenset(["o1"])):
            result = self.check_claims([replace(self.pipe,cents=self.delta,affected_keys=keys)],self.proof)
            self.assertFalse(result.eligible_for_draft_pr)
            self.assertEqual(result.residual_cents,self.delta)

    def test_incomplete_or_wrong_keys_and_refs(self):
        for bad in (replace(self.pipe,affected_keys=frozenset(sorted(self.keys)[:1])),
                    replace(self.pipe,affected_keys=frozenset(["unknown",*sorted(self.keys)[1:]])),
                    replace(self.pipe,evidence_refs=("source",))):
            result = self.check_claims([self.source,bad],self.proof)
            self.assertEqual(result.residual_cents,-1100000)
            self.assertFalse(result.eligible_for_draft_pr)

    def test_no_proof_or_duplicate(self):
        self.assertFalse(self.check_claims([self.source,self.pipe],None).eligible_for_draft_pr)
        self.assertFalse(self.check_claims([self.source,self.pipe,self.pipe],self.proof).eligible_for_draft_pr)

    def test_exact_join_patch(self):
        def guard(sql):
            return verify_patch_is_join_only(original_sql=self.new, patched_sql=sql,
                                             allowed_join_columns=["store_id"])
        self.assertEqual(guard(self.old),(True,"ok_ast_verified"))
        for bad in (self.old+" OR TRUE",self.old+" WHERE false",self.old+"; SELECT 1",
                    self.old.replace("o.store_id = s.store_id","o.store_id = o.store_id")):
            self.assertFalse(guard(bad)[0])

    def test_real_dbt_regression_including_offsetting_amounts(self):
        verify_case()
