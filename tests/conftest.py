import json
from pathlib import Path

import pytest

from dii.builder import SPECS, build_case


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def built(tmp_path_factory):
    """case_001 (A), case_002 (B), case_003 (B without control) and an ad-hoc copy of B without control."""
    root = tmp_path_factory.mktemp("build")
    cases, solutions = root / "cases", root / "solutions"
    for spec in ("case_001.json", "case_002.json", "case_003.json"):
        build_case(SPECS / spec, cases_dir=cases, solutions_dir=solutions)
    nocontrol = load(SPECS / "case_002.json") | {"case_id": "case_002_nocontrol", "source_control": False}
    spec_path = root / "case_002_nocontrol.json"
    spec_path.write_text(json.dumps(nocontrol), encoding="utf-8")
    build_case(spec_path, cases_dir=cases, solutions_dir=solutions)
    return cases, solutions


@pytest.fixture(scope="session")
def built_team(tmp_path_factory):
    """The section 5 demo: case_004 (source EUR 93,000, dashboard EUR 82,000) and case_005 (source total hidden)."""
    root = tmp_path_factory.mktemp("build_team")
    cases, solutions = root / "cases", root / "solutions"
    for spec in ("case_004.json", "case_005.json"):
        build_case(SPECS / spec, cases_dir=cases, solutions_dir=solutions)
    return cases, solutions


@pytest.fixture(scope="session")
def built_dev(tmp_path_factory):
    """Every development case, built once (section 6)."""
    root = tmp_path_factory.mktemp("build_dev")
    cases, solutions = root / "cases", root / "solutions"
    for spec in sorted(SPECS.glob("case_00*.json")):
        build_case(spec, cases_dir=cases, solutions_dir=solutions)
    return cases, solutions
