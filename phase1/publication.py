"""Persist publication intent separately from approval. No GitHub secrets in the API."""
import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from git_export import verify
from review import checked
from service_store import Conflict, fingerprint, now


class Destination(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    preset: Literal["shop", "invoices-b01"]
    repository: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9-]*/[a-zA-Z0-9][a-zA-Z0-9_.-]*$")
    repository_id: int = Field(strict=True, gt=0)
    base: Literal["main"] = "main"
    base_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    reviewer: str = Field(min_length=1, max_length=80)


def destination(item):
    path = os.getenv("DII_DEMO_CONFIG")
    if not path:
        return None
    try:
        config = Destination.model_validate_json(Path(path).read_bytes())
    except (OSError, ValueError):
        return None
    if (config.preset != item["incident"]["preset"]
            or config.repository.lower().removesuffix(".git") == "kostas221/data-incident-investigator"):
        return None
    return config.model_dump()


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    destination_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def allowed(item):
    verify(item)
    target = destination(item)
    if (not target or target != item["decision"].get("destination")
            or fingerprint(target) != item["decision"].get("destination_hash")):
        raise Conflict("No matching approved demo repository. Local export only.")
    if item["decision"]["actor"] != target["reviewer"]:
        raise Conflict("Reviewer is not authorized for this repository")
    return target


def enqueue(store, pid, body):
    item = checked(store, pid)
    if item["state"] == "stale":
        return {"state": "stale"}
    if item["state"] not in {"approved", "publishing", "published"}:
        raise Conflict("Review and approve before requesting publication")
    target = allowed(item)
    if body.proposal_hash != item["proposal"]["id"] or body.destination_hash != fingerprint(target):
        raise Conflict("Proposal or destination changed")
    if item["state"] == "approved":
        item["publication"] = {"repository": target["repository"], "base_sha": target["base_sha"],
                                   "proposal_hash": body.proposal_hash, "requested_at": now(),
                                   "branch": "dii/fix-" + pid, "attempts": 0,
                                   "decision_hash": fingerprint(item["decision"])}
        item["state"] = "publishing"
        store.event(item, "publishing", role="publisher", repository=target["repository"])
    return {"state": item["state"], "branch": item["publication"]["branch"],
            "pr_url": item["publication"].get("pr_url")}
