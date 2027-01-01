import json
from pathlib import Path

import pytest

from dii.builder import SPECS, build_case


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def built_dev(tmp_path_factory):
    """Every development case, built once (section 6)."""
    root = tmp_path_factory.mktemp("build_dev")
    cases, solutions = root / "cases", root / "solutions"
    for spec in sorted(SPECS.glob("case_00*.json")):
        build_case(spec, cases_dir=cases, solutions_dir=solutions)
    return cases, solutions


@pytest.fixture(scope="session")
def built(built_dev, tmp_path_factory):
    """Reuse built_dev cases plus an ad-hoc copy of case_002 without source_control."""
    cases_dev, solutions_dev = built_dev
    cases, solutions = cases_dev, solutions_dev
    nocontrol_dir = cases / "case_002_nocontrol"
    if not nocontrol_dir.exists():
        root = tmp_path_factory.mktemp("nocontrol")
        nocontrol = load(SPECS / "case_002.json") | {"case_id": "case_002_nocontrol", "source_control": False}
        spec_path = root / "case_002_nocontrol.json"
        spec_path.write_text(json.dumps(nocontrol), encoding="utf-8")
        build_case(spec_path, cases_dir=cases, solutions_dir=solutions)
    return cases, solutions


@pytest.fixture(scope="session")
def built_team(built_dev):
    """The section 5 demo: reuses built_dev (case_004 and case_005)."""
    return built_dev
