"""Build the reviewed patch in a clean Git repository. The user's checkout is never staged."""
import os
import subprocess
import tempfile
from dataclasses import dataclass
from difflib import unified_diff
from hashlib import sha256
from pathlib import Path

from artifacts import portable_text
from contracts import ProjectSpec, relation
from remediation import HERE, _policy_for, stage, transform
from review import current
from service_store import Conflict, fingerprint


@dataclass(frozen=True)
class Export:
    patch: bytes
    base_tree: str
    tree: str
    files: dict[str, str]
    base_zip: bytes


def verify(item):
    p = item["proposal"]
    d = item.get("decision", {})
    if (item["state"] not in {"approved", "publishing", "published"}
            or d.get("decision") != "approve" or not d.get("actor")
            or d.get("proposal_hash") != p["id"] or not current(item)):
        raise Conflict("An active approval for these exact inputs is required")
    results = p["red_green_results"]
    if ([c["status"] for c in results["checks"]] != ["fail", "pass", "fail"]
            or any(results[stage_name][kind]["status"] != expected
                   for stage_name, expected in (("red", "fail"), ("green", "pass"))
                   for kind in ("singular", "unit"))
            or p["validation_state"] != "awaiting_human_review"):
        raise Conflict("Incomplete validation")


def reviewed_files(item, root):
    verify(item)
    preset = item["incident"]["preset"]
    p = item["proposal"]
    project, project_hash = stage(preset, root)
    shop = preset == "shop"
    spec = ProjectSpec.load((root / ("shop.json" if shop else "project.json")).read_bytes())
    name = spec.observed_relation.split(".")[1]
    model = f"models/{name}.sql"
    paths = [model, "tests/assert_remediation_contract.sql", f"models/unit_{name}_preserves_contract.yml"]
    if (p["allowed_paths"] != paths or set(p["tests"]) != set(paths[1:])
            or project_hash != p["project_hash"] or p["contract_hash"] != p["evidence_refs"]["project"]):
        raise Conflict("Unexpected export path or project")
    source = (HERE.parent / "demo/case_004/sql/after" / (name + ".sql")) if shop else root / "invoice_id_only.sql"
    original = portable_text(source)
    if sha256(original).hexdigest() != p["base_sha"]:
        raise Conflict("Incident SQL changed")
    bindings = {r.split(".")[1]: relation(r) for r in spec.model_inputs}
    candidate, _ = transform(original, (project / model).read_bytes(), bindings, _policy_for(spec)[0])
    diff = "".join(unified_diff(original.decode().splitlines(True), candidate.decode().splitlines(True),
                                fromfile="a/" + model, tofile="b/" + model))
    if diff != p["sql_diff"] or fingerprint(p["tests"]) != p["test_hash"]:
        raise Conflict("Reviewed bytes differ from the approved change")
    (project / model).write_bytes(original)
    return project, {model: candidate.decode(), **p["tests"]}


def git(repo, *args, data=None, date="2000-01-01T00:00:00+00:00"):
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "PATHEXT"}}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               HOME=str(repo.parent), GIT_AUTHOR_NAME="DII Reviewer", GIT_COMMITTER_NAME="DII Reviewer",
               GIT_AUTHOR_EMAIL="review@dii.invalid", GIT_COMMITTER_EMAIL="review@dii.invalid",
               GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    result = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.hooksPath=" + str(repo.parent / "no-hooks"),
                             *args], cwd=repo, env=env, input=data, capture_output=True, timeout=20, check=False)
    if result.returncode:
        raise Conflict("Git could not verify the export: " + args[0])
    return result.stdout


def build_export(item):
    with tempfile.TemporaryDirectory(prefix="dii_export_") as folder:
        repo, files = reviewed_files(item, Path(folder))
        git(repo, "init", "--quiet", "--initial-branch=main", "--template=")
        git(repo, "add", "--all")
        git(repo, "commit", "-qm", "Replay the incident before correction")
        base_tree = git(repo, "write-tree").decode().strip()
        archive = git(repo, "archive", "--format=zip", "HEAD")
        for path, content in files.items():
            (repo / path).write_bytes(content.encode())
        git(repo, "add", "--", *files)
        changed = git(repo, "diff", "--cached", "--name-only", "-z").decode().strip("\0").split("\0")
        if sorted(changed) != sorted(files):
            raise Conflict("Unexpected final Git diff")
        for path, content in files.items():
            if git(repo, "show", ":" + path) != content.encode():
                raise Conflict("Git changed a reviewed file")
        tree = git(repo, "write-tree").decode().strip()
        git(repo, "commit", "-qm", "Restore JOIN contract and add dbt regression coverage",
            "-m", "DII proposal " + item["proposal"]["id"], date=item["decision"]["timestamp"])
        patch = git(repo, "format-patch", "--stdout", "--no-signature", "--full-index", "-1", "HEAD")
        git(repo, "checkout", "--detach", "HEAD^")
        git(repo, "am", "--whitespace=nowarn", data=patch)
        if git(repo, "write-tree").decode().strip() != tree:
            raise Conflict("git am did not reproduce the reviewed tree")
        return Export(patch, base_tree, tree, files, archive)
