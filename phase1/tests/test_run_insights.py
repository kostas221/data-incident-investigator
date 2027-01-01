import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_service import client, submit


class DashboardEvidence(unittest.TestCase):
    def test_snapshot_and_download_integrity(self):
        with tempfile.TemporaryDirectory() as tmp, client(Path(tmp) / "test.db") as c:
            url = submit(c)
            self.assertIn("event: complete", c.get(url + "/events").text)
            data = c.get(url + "/insights").json()
            self.assertEqual(data["summary"]["failing_rows"], 60)
            self.assertTrue(data["summary"]["hints"])
            self.assertEqual(data["join"]["status"], "empirical_unique_on_snapshot")
            self.assertIn("implementation:", c.get(url + "/exports/odcs").text)
            lineage = c.get(url + "/exports/openlineage").json()
            self.assertTrue(lineage["facets"]["columnLineage"]["fields"])
            store = c.app.state.store
            item = store.read(url.split("/")[-1])
            item["evidence"]["insights"]["join"]["status"] = "altered"
            with patch.object(store, "read", return_value=item):
                for suffix in ("/insights", "/exports/odcs", "/exports/openlineage"):
                    self.assertEqual(c.get(url + suffix).status_code, 409)
