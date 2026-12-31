"""Prepare isolated pilot and comparison inputs without running workers."""

import hashlib
import json
from pathlib import Path

from quality.cases import load_case
from quality.snapshots import ROOT, materialize

LIVE = ROOT.parent / "live-v1"
PILOT = ("S31", "I42")
PERIODS = ("2026-08-19", "2026-08-26")
INPUTS = {
    "S31": ({"a": 4100}, {"b": 3900, "c!": 200}, (4100, 4100), (4100, 3900), "join"),
    "I42": ([("r", "a", 2200)], [("r", "b", 1420)], (2200, 1420), (2200, 1420), "same"),
    "S57": (
        {"a": 5000},
        {"b": 5000, "c!": 650, "d!": 350},
        (5000, 6000),
        (5000, 5000),
        "join",
    ),
    "I63": (
        [("r", "a", 9000)],
        [("r", "b", 1200), ("s", "b", 1800), ("t", "b", 1500)],
        (9000, 4500),
        (9000, 13500),
        "join",
    ),
    "S18": ({"a": 8000}, {"b": 7100, "c!": 900}, None, (8000, 7100), "join"),
    "I27": (
        [("r", "a", 3700)],
        [("r", "b", 1300), ("s", "b", 550), ("r", "c", 1700)],
        None,
        (3700, 5400),
        "join",
    ),
    "S86": ({"a": 4600}, {"b": 2200, "c": 3100}, (4600, 5300), (4600, 5300), "offset"),
    "I94": (
        [("r", "a", 6400)],
        [("r", "b", 2000), ("s", "c", 4400)],
        (6400, 6400),
        (6400, 6400),
        "join",
    ),
    "S73": ({"a": 7800}, {"b": 4300, "c": 1200}, (7800, 5500), (7800, 5500), "same"),
    "I15": (
        [("r", "a", 6600)],
        [("r", "b", 1100), ("s", "b", 2200)],
        (6600, 3300),
        (6600, 6600),
        "join",
    ),
}


def prepare(split):
    if split not in ("pilot", "comparison"):
        raise ValueError(split)
    text = Path(__file__).with_name("live.inputs.json").read_text(encoding="utf-8")
    if (
        hashlib.sha256(text.encode()).hexdigest()
        != "3a7acd5a9ac1d7ac8900723fdb91e14ade7a588ffed0d9fb687fe185df126c92"
    ):
        raise ValueError("Live inputs changed")
    frozen = json.loads(text)
    if set(frozen) != set(INPUTS):
        raise ValueError("Unexpected cohort")
    selected = {k: v for k, v in INPUTS.items() if (k in PILOT) == (split == "pilot")}
    materialize(LIVE, selected, PERIODS)
    return [load_case(LIVE / k, frozen[k]) for k in selected]


if __name__ == "__main__":
    for split in ("pilot", "comparison"):
        print(split, len(prepare(split)))
