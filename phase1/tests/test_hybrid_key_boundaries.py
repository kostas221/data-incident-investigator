import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import duckdb

from artifacts import lock_entries
from hybrid import calculate, diagnose, evidence, format_key
from hybrid_worker import compact, expand
from quality.agents import solve
from quality.explore import tools, verified_input
from tests.test_agents import call


class HybridKeyBoundaries(unittest.TestCase):
    def make_bundle(self, folder, count, *, null_key=False):
        source, spec, _ = verified_input("I202")
        for path in source.iterdir():
            if path.name == "snapshot.duckdb":
                continue
            if path.is_dir():
                shutil.copytree(path, folder / path.name)
            else:
                shutil.copyfile(path, folder / path.name)
        case_file = folder / "case.json"
        case = json.loads(case_file.read_bytes())
        alert = case["alert"]
        baseline, current = alert["baseline_period"], alert["current_period"]
        keys = [
            ("a/b", "c"),
            ("a", "b/c"),
            ("é", "INV"),
            ("e\u0301", "INV"),
            ("Αθήνα", "账单"),
            ("n", "INV-10 "),
            ("n", "INV-10"),
            ("n", ""),
            ("n", " "),
            ("N", "INV-10"),
            ("[n", "INV-10"),
        ]
        keys.extend(("ledger", f"INV-{i:04d}") for i in range(count - len(keys)))
        if null_key:
            keys[-1] = ("ledger", None)
        staged = [
            (*key, baseline if i == 0 else current, 100) for i, key in enumerate(keys)
        ]
        published = staged.copy()
        published[2] = (*keys[2], current, 101)
        published[3] = (*keys[3], current, 99)
        daily = [(baseline, 100, 1), (current, (count - 1) * 100, count - 1)]
        alert.update(
            baseline_cents=100,
            observed_cents=daily[1][1],
            delta_cents=daily[1][1] - 100,
        )
        case_file.write_text(json.dumps(case), encoding="utf-8")
        columns = ", ".join(f"{key} VARCHAR" for key in spec.business_key)
        with duckdb.connect(str(folder / "snapshot.duckdb")) as db:
            for schema in {
                name.split(".")[0]
                for name in (
                    spec.expected_relation,
                    spec.observed_relation,
                    spec.source_relation,
                )
            }:
                db.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")
            for table, rows in (
                (spec.expected_relation, staged),
                (spec.observed_relation, published),
            ):
                db.execute(
                    f"CREATE TABLE {table} ({columns}, {spec.period_column} DATE, {spec.amount_column} BIGINT)"
                )
                db.executemany(f"INSERT INTO {table} VALUES (?, ?, ?, ?)", rows)
            control = spec.source_relation
            db.execute(
                f"CREATE TABLE {control} ({spec.period_column} DATE, {spec.metric_amount_column} BIGINT, {spec.source_count_column} BIGINT)"
            )
            db.executemany(f"INSERT INTO {control} VALUES (?, ?, ?)", daily)
        lock_path = folder / "lock.json"
        lock = json.loads(lock_path.read_bytes())
        lock["inputs"] = lock_entries(
            folder, folder / "spec.json", folder / "metric.sql"
        )
        lock_path.write_text(json.dumps(lock), encoding="utf-8")
        return (folder, spec, alert), keys

    def test_paging_preserves_keys_and_offsetting_changes(self):
        for count in (31, 32, 33, 1024):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as tmp:
                self.check_projection(Path(tmp), count)

    def check_projection(self, folder, count):
        item, keys = self.make_bundle(folder, count)
        requests = {"data": [], "pipeline": []}

        def logged_tools(folder, spec, role, log):
            query = tools(folder, spec, role, log)

            def read(name, selected=None):
                if name == "rows":
                    requests[role].append(len(selected))
                return query(name, selected)

            return read

        expected_changes = [
            {"key": format_key(k), "reason": "amount"} for k in keys[2:4]
        ]

        def invoke(role, messages, options, deadline):
            names = ["control", "staged_daily", "staged_rows", "published_rows"]
            if len(messages) == 2:
                return [call(name) for name in names]
            _, mapping = compact(messages)
            self.assertEqual(bool(mapping), count > 32)
            changes = (
                [{"key": "group0", "reason": "amount"}] if mapping else expected_changes
            )
            return expand(
                [
                    call(
                        "submit",
                        changes=changes,
                        control_status="verified",
                        citations=names,
                    )
                ],
                mapping,
            )

        with patch("quality.agents.tools", side_effect=logged_tools):
            decision, audit, error = solve(item, "single", invoke, grounded=True)
        self.assertIsNone(error)
        self.assertCountEqual(decision["changes"], expected_changes)
        sizes = [32] * (count // 32) + ([count % 32] if count % 32 else [])
        self.assertEqual(requests, {"data": sizes, "pipeline": sizes})
        refs = evidence(audit)
        for name in ("staged_rows", "published_rows"):
            self.assertEqual([tuple(row[:-2]) for row in refs[name]], sorted(keys))
        result = calculate(
            item[2],
            2,
            refs["staged_rows"],
            refs["published_rows"],
            refs["staged_daily"],
            refs["control"],
        )
        self.assertEqual((result.impact_cents, result.residual_cents), (0, 0))

    def test_key_encoding_preserves_empty_whitespace_unicode_and_integer_components(self):
        examples = (
            (("n", ""), '["n",""]'),
            (("n", " "), "n/ "),
            (("n", "INV-10 "), "n/INV-10 "),
            (("n", "INV-10"), "n/INV-10"),
            (("é", "INV"), "é/INV"),
            (("e\u0301", "INV"), "e\u0301/INV"),
            (("n", 7), '["n",7]'),
            (("n", "7"), "n/7"),
        )
        for key, expected in examples:
            with self.subTest(key=key):
                self.assertEqual(format_key(key), expected)

    def test_abstains_before_row_fetch_on_oversize_or_null_keys(self):
        for count, null_key, reason in (
            (1025, False, "row_limit"),
            (33, True, "null_business_key"),
        ):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as tmp:
                item, _ = self.make_bundle(Path(tmp), count, null_key=null_key)

                def invoke(role, messages, options, deadline):
                    self.assertEqual(len(messages), 2)
                    return [call("staged_rows")]

                report = diagnose(item, invoke, "single")
                self.assertEqual(report["verdict"], "abstained")
                self.assertEqual(report["reason"], reason)
                self.assertFalse(report["verified"])
                self.assertNotIn("changes", report)
