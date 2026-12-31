"""Input integrity only. Do not execute routes on the comparison set."""
import unittest

from quality.live import prepare
from quality.oracle import live_labels, load_labels


class LiveInputs(unittest.TestCase):
    def test_separation(self):
        seen = set(load_labels())
        snapshots = set()
        for split, count in (("pilot", 2), ("comparison", 8)):
            cases = prepare(split)
            ids = {case.case_id for case in cases}
            self.assertEqual(len(ids), count)
            self.assertEqual(ids, set(live_labels(split)))
            self.assertFalse(seen & ids)
            seen.update(ids)
            self.assertEqual(sum(c.family == "shop" for c in cases), count // 2)
            for case in cases:
                self.assertNotIn("oracle", case.report)
                self.assertNotIn("category", case.report)
                snapshots.add(case.report["input_sha256"]["snapshot"])
        self.assertEqual(len(snapshots), 10)
