import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from join_checks import render_model
from tests.test_service import client, headers, submit


class DashboardEvidence(unittest.TestCase):
    def test_snapshot_and_download_integrity(self):
        with tempfile.TemporaryDirectory() as tmp, client(Path(tmp) / "test.db") as c:
            url = submit(c)
            self.assertIn("event: complete", c.get(url + "/events").text)
            data = c.get(url + "/insights").json()
            self.assertEqual(data["summary"]["failing_rows"], 60)
            self.assertTrue(data["summary"]["hints"])
            self.assertEqual(data["join"]["status"], "refuted_row_loss")
            self.assertEqual(data["join"]["extra_rows"], 0)
            self.assertEqual(data["join"]["lost_rows"], 60)
            self.assertIn("implementation:", c.get(url + "/exports/odcs").text)
            lineage = c.get(url + "/exports/openlineage").json()
            self.assertTrue(lineage["facets"]["columnLineage"]["fields"])
            store = c.app.state.store
            item = store.read(url.split("/")[-1])
            item["evidence"]["insights"]["join"]["status"] = "altered"
            with patch.object(store, "read", return_value=item):
                for suffix in ("/insights", "/exports/odcs", "/exports/openlineage"):
                    self.assertEqual(c.get(url + suffix).status_code, 409)

    def test_unknown_join_preserves_diagnostics_and_blocks_proposal(self):
        def filtered_model(raw, spec):
            return render_model(raw, spec) + " WHERE TRUE"

        with (
            patch("run_insights.render_model", side_effect=filtered_model),
            tempfile.TemporaryDirectory() as tmp,
            client(Path(tmp) / "test.db") as c,
        ):
            url = submit(c)
            self.assertIn("event: complete", c.get(url + "/events").text)
            insights = c.get(url + "/insights").json()
            self.assertEqual(insights["join"]["status"], "unknown")
            self.assertFalse(insights["join"]["safe"])
            self.assertTrue(insights["summary"]["failing_rows"])
            self.assertEqual(c.get(url + "/exports/odcs").status_code, 200)
            self.assertNotIn("proposals", c.get(url).json()["allowed_actions"])
            self.assertEqual(c.post(url + "/proposals", headers=headers()).status_code, 409)
