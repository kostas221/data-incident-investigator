"""Separate, operator-confirmed GitHub App publisher for a single dedicated demo repo."""
import argparse
import os
import sys
import time
from getpass import getpass
from pathlib import Path
from uuid import uuid4

import httpx

from git_export import build_export
from publication import allowed
from review import checked
from service_store import Conflict, Missing, Store, fingerprint, now


class Stale(Conflict):
    pass


def operator_name():
    """Use the OS account, never the editable author label or an environment variable."""
    if os.name == "nt":
        import ctypes
        name = ctypes.create_unicode_buffer(257)
        size = ctypes.c_ulong(len(name))
        if not ctypes.windll.advapi32.GetUserNameW(name, ctypes.byref(size)):
            raise Conflict("Could not verify the operator")
        return name.value
    import pwd
    return pwd.getpwuid(os.geteuid()).pw_name


def github(client, config, pid, export, recheck):
    """Only create immutable objects, one new ref and a draft. Never update a ref or merge."""
    repo = config["repository"]
    rid = config["repository_id"]
    base = config["base_sha"]
    branch = "dii/fix-" + pid
    root = "/repos/" + repo

    def request(method, path, *, missing=False, **kwargs):
        response = client.request(method, path, **kwargs)
        if response.status_code == 404 and missing:
            return None
        response.raise_for_status()
        return response.json()

    def get(path, **kwargs):
        return request("GET", root + path, **kwargs)

    def post(path, **body):
        recheck()
        return request("POST", root + path, json=body)

    access = request("GET", "/installation/repositories")
    if (access["total_count"] != 1 or len(access["repositories"]) != 1
            or access["repositories"][0]["id"] != rid or access["repositories"][0]["full_name"] != repo):
        raise Conflict("Expected a single-repository GitHub App installation token")

    def check_base():
        if get("/git/ref/heads/main")["object"]["sha"] != base:
            raise Stale("Base commit changed")
        if get("/git/commits/" + base)["tree"]["sha"] != export.base_tree:
            raise Stale("Remote tree differs from the incident base")

    def check_head():
        ref = get("/git/ref/heads/" + branch, missing=True)
        if not ref:
            return None
        head = ref["object"]["sha"]
        commit = get("/git/commits/" + head)
        if (commit["tree"]["sha"] != export.tree or [p["sha"] for p in commit["parents"]] != [base]):
            raise Stale("Unexpected branch content")
        return head

    def validate(pr, head):
        if (not head or not pr["draft"] or pr["state"] != "open" or pr["head"]["sha"] != head
                or pr["head"]["ref"] != branch or pr["head"]["repo"]["id"] != rid
                or pr["base"]["sha"] != base or pr["base"]["ref"] != "main" or pr["base"]["repo"]["id"] != rid
                or type(pr["number"]) is not int):
            raise Stale("Existing PR is not the expected open draft")
        return {"pr_url": f"https://github.com/{repo}/pull/{pr['number']}", "head_sha": head}

    def find(head):
        prs = get("/pulls", params={"state": "all", "head": repo.split("/")[0] + ":" + branch})
        if len(prs) > 1:
            raise Conflict("Ambiguous PR history")
        return validate(prs[0], head) if prs else None

    check_base()
    head = check_head()
    existing = find(head)
    if existing:
        return existing
    if not head:
        entries = [{"path": name, "mode": "100644", "type": "blob", "content": value}
                   for name, value in export.files.items()]
        tree = post("/git/trees", base_tree=export.base_tree, tree=entries)
        if tree["sha"] != export.tree:
            raise Stale("Remote Git tree differs from verified git am result")
        commit = post("/git/commits", message="Restore JOIN contract and add regression tests",
                      tree=export.tree, parents=[base])
        check_base()
        post("/git/refs", ref="refs/heads/" + branch, sha=commit["sha"])
        head = check_head()
        if head != commit["sha"]:
            raise Stale("Branch verification failed")
    check_base()
    if check_head() != head:
        raise Stale("Branch changed")
    try:
        pr = post("/pulls", title="Restore JOIN contract and add dbt regression coverage",
                  head=branch, base="main", draft=True,
                  body=f"Local validation {pid}. Includes the reviewed SQL and two regression tests.")
    except (httpx.TransportError, httpx.HTTPStatusError):
        existing = find(head)
        if existing:
            return existing
        raise
    return validate(pr, head)


def validate_request(item, expected_hash):
    target = allowed(item)
    intent = item.get("publication", {})
    if (item["state"] != "publishing" or item["proposal"]["id"] != expected_hash
            or intent.get("proposal_hash") != expected_hash or intent.get("decision_hash") != fingerprint(item["decision"])
            or intent.get("branch") != "dii/fix-" + item["id"]
            or intent.get("repository") != target["repository"] or intent.get("base_sha") != target["base_sha"]):
        raise Conflict("Publication intent or approval changed")
    return target


def publish(store, pid, expected_hash, client):
    token = uuid4().hex
    with store.transaction():
        item = checked(store, pid)
        if item["state"] == "published":
            return item["publication"]["pr_url"]
        target = validate_request(item, expected_hash)
        intent = item["publication"]
        if intent.get("lease", {}).get("until", 0) > time.time():
            raise Conflict("Another publisher is active")
        intent["lease"] = {"token": token, "until": time.time() + 300}
        intent["attempts"] += 1
        intent.pop("error", None)
        store.event(item, "publication_started", role="publisher", attempt=intent["attempts"])

    def recheck():
        with store.transaction():
            fresh = checked(store, pid)
            lease = fresh["publication"].get("lease", {})
            if (lease.get("token") != token or lease["until"] <= time.time()
                    or validate_request(fresh, expected_hash) != target):
                raise Conflict("Publication lease or destination changed")

    result = None
    failure = None
    try:
        export = build_export(item)
        recheck()
        result = github(client, target, pid, export, recheck)
    except Exception as exc:  # noqa: BLE001 - release the lease and re-raise after recording the failed attempt
        failure = exc
    with store.transaction():
        latest = store.load(pid, True)
        info = latest["publication"]
        if info.get("lease", {}).get("token") != token:
            raise Conflict("Publisher lease lost")
        info.pop("lease")
        if failure is not None:
            info["error"] = type(failure).__name__
            if isinstance(failure, Stale):
                latest["state"] = "stale"
            store.event(latest, "publication_failed", role="publisher", reason=info["error"])
        else:
            info.update(result, published_at=now())
            latest["state"] = "published"
            store.event(latest, "published", role="publisher", **result)
    if failure is not None:
        raise failure
    return result["pr_url"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proposal_id")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--db", type=Path)
    group.add_argument("--postgres", action="store_true")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        parser.error("Use a trusted interactive terminal")
    if args.db and not args.db.is_file():
        parser.error("Unknown service database")
    store = Store(os.environ["DII_DATABASE_URL"] if args.postgres else args.db, args.postgres)
    try:
        item = store.read(args.proposal_id)
        digest = item["proposal"]["id"]
        target = validate_request(item, digest)
        if operator_name() != target["reviewer"]:
            raise Conflict("Only the configured reviewer may confirm this request")
        print("Reviewer", target["reviewer"], "Destination", target["repository"], "Base", target["base_sha"])
        print("Review in the local dashboard. Confirm the full proposal hash from Validation inputs and hashes.")
        if input("Approved proposal hash: ").strip() != digest:
            raise Conflict("Confirmation mismatch")
        token = getpass("Single-repository GitHub App installation token: ").strip()
        if not token:
            raise Conflict("Missing installation token")
        with httpx.Client(base_url="https://api.github.com", follow_redirects=False, trust_env=False,
                          timeout=12, headers={"Authorization": "Bearer " + token,
                                               "Accept": "application/vnd.github+json"}) as client:
            print(publish(store, item["id"], digest, client))
    except (Conflict, Missing, KeyError, httpx.HTTPError, OSError) as exc:
        parser.error("No verified publication result. Inspect the proposal before retrying. " + type(exc).__name__)
    finally:
        store.db.close()


if __name__ == "__main__":
    main()
