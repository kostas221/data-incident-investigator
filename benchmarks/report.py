"""Summarize the published development measurements without inference."""
import json
from itertools import product
from pathlib import Path
from statistics import mean

data = json.loads(Path(__file__).with_name("dev.json").read_text(encoding="utf-8"))
meta, rows = data["meta"], data["rows"]
expected = set(product(meta["cases"], meta["archs"], range(1, meta["attempts"] + 1)))
observed = {(r["case_id"], r["arch"], r["attempt"]) for r in rows}
if expected != observed or len(rows) != len(expected) or len(rows) != 72:
    raise ValueError("Incomplete or duplicated development measurements")

print("Development only | 8 cases | 3 attempts per case | 3 architectures")
for arch in meta["archs"]:
    group = [r for r in rows if r["arch"] == arch]
    passed = sum(r["success"] for r in group)
    cost = sum(r["cost_usd"] for r in group)
    seconds = mean(r["seconds"] for r in group)
    error = mean(r["amount_error_cents"] for r in group) / 100
    print(f"{arch:6}  {passed}/{len(group)} passed  mean {seconds:.2f}s  "
          f"total ${cost:.6f}  mean amount error EUR {error:.2f}")
for r in rows:
    if not r["success"] or r["recheck"]:
        print(r["case_id"], r["arch"], r["attempt"], "pass" if r["success"] else "fail",
              "recheck" if r["recheck"] else "no recheck")
