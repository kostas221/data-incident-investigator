import sqlite3
import unittest

from quality.compare import BOUND, CAP, reserve, schedule


class Comparison(unittest.TestCase):
    def test_schedule_and_budget(self):
        plan = list(schedule(range(8)))
        self.assertEqual(len(set(plan)), 96)
        self.assertLessEqual(72 * 3 * BOUND, CAP)
        with sqlite3.connect(":memory:") as db:
            db.execute(
                "create table trials(id text primary key,cost integer,result text)"
            )
            self.assertTrue(reserve(db, "trial", CAP))
            with self.assertRaises(RuntimeError):
                reserve(db, "trial", CAP)
            with self.assertRaises(RuntimeError):
                reserve(db, "extra", 1)
            db.execute("update trials set result='{}'")
            db.commit()
            self.assertFalse(reserve(db, "trial", CAP))
