"""Local reviewer decisions on immutable validation results. No publishing credentials."""
import json
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from artifacts import lock_entries, portable_text
from remediation import HERE
from service_store import Conflict, Missing, fingerprint, now


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    actor: str = Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$")
    decision: Literal["approve", "reject"]
    proposal_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    destination_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def current(item):
    p = item["proposal"]
    try:
        preset = item["incident"]["preset"]
        files = json.loads((HERE / "projects/remediation.lock.json").read_bytes())[preset]
        if preset == "shop" and lock_entries(HERE.parent / "demo/case_004", HERE / "projects/shop.json",
                                             HERE.parent / "dbt_project/models/fct_daily_revenue.sql") != p["evidence_refs"]:
            return False
        source = (HERE.parent / "demo/case_004/sql/after/int_orders_with_store.sql" if preset == "shop"
                  else HERE / "projects/invoices/variants/invoice_id_only.sql")
        return (datetime.now(UTC) < datetime.fromisoformat(p["expires_at"])
                and fingerprint({k: v for k, v in p.items() if k != "id"}) == p["id"]
                and fingerprint(p["tests"]) == p["test_hash"]
                and sha256(p["sql_diff"].encode()).hexdigest() == p["patch_hash"]
                and sha256(portable_text(source)).hexdigest() == p["base_sha"]
                and fingerprint(files) == p["project_hash"] == item["incident"]["project_version"]
                and all(sha256(portable_text(HERE / name)).hexdigest() == digest for name, digest in files.items()))
    except (OSError, KeyError, ValueError, TypeError):
        return False


def source_current(store, item):
    source = item["proposal"].get("source")
    if not source:
        return item.get("options", {}).get("mode") != "hybrid"
    try:
        parent = store.load(item["parent_run_id"])
        return (parent["id"] == source["run_id"] == item["proposal"]["run_id"]
                and parent["state"] == "complete" and parent["incident"] == item["incident"]
                and parent["incident_id"] == item["incident_id"]
                and source["report_hash"] == item["source_report_hash"] == parent["report_hash"] == fingerprint(parent["report"])
                and source["evidence_hash"] == parent["evidence_hash"] == fingerprint(parent["evidence"]))
    except (Missing, KeyError, TypeError):
        return False


def checked(store, pid):
    item = store.load(pid, True)
    if item["kind"] != "proposal":
        raise Missing
    if item["state"] in {"approved", "ready_for_review", "publishing"} and (not current(item) or not source_current(store, item)):
        item["state"] = "stale"
        store.event(item, "stale", role="verifier")
    return item


def decide(store, pid, body):
    item = checked(store, pid)
    if item["state"] == "stale":
        return {"state": "stale"}
    if item["state"] != "ready_for_review" or item["proposal"]["id"] != body.proposal_hash:
        raise Conflict("Proposal changed or has already been reviewed")
    from publication import destination
    target = destination(item) if body.destination_hash else None
    if body.destination_hash and (not target or fingerprint(target) != body.destination_hash):
        raise Conflict("Demo destination changed")
    item["decision"] = dict(body.model_dump(), timestamp=now(), destination=target)
    item["state"] = "approved" if body.decision == "approve" else "rejected"
    store.event(item, item["state"], role="reviewer", proposal_hash=body.proposal_hash)
    return {"state": item["state"], "decision": item["decision"]}
