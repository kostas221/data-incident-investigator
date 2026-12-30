"""Exercise real Git and dbt, a disposable queue and a network-free GitHub transport."""
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from git_export import build_export
from publisher import Stale, publish
from remediation import remediate
from serve import create_app
from service_store import Conflict, fingerprint
from service_worker import catalog

TARGET = {"preset": "shop", "repository": "demo/incident-fixture", "repository_id": 123,
              "base": "main", "base_sha": "a"*40, "reviewer": "Demo reviewer"}


class GitHub:
    def __init__(self, export):
        self.export = export
        self.base = TARGET["base_sha"]
        self.head = None
        self.prs = []
        self.posts = []
        self.timeout = False

    def request(self, req):
        path = req.url.path.removeprefix("/repos/" + TARGET["repository"])
        if req.method == "GET":
            if path == "/installation/repositories":
                data = {"total_count": 1, "repositories": [{"id":123, "full_name":TARGET["repository"]}]}
            elif path == "/git/ref/heads/main":
                data = {"object":{"sha":self.base}}
            elif path.startswith("/git/ref/heads/dii/fix-"):
                if not self.head:
                    return httpx.Response(404)
                data = {"object":{"sha":self.head}}
            elif path == "/git/commits/" + self.base:
                data = {"tree":{"sha":self.export.base_tree}}
            elif self.head and path == "/git/commits/" + self.head:
                data = {"tree":{"sha":self.export.tree}, "parents":[{"sha":self.base}]}
            elif path == "/pulls":
                assert req.url.params["head"].startswith("demo:dii/fix-")
                data = self.prs
            else:
                raise AssertionError(path)
            return httpx.Response(200, json=data)
        self.posts.append(path)
        body = json.loads(req.content)
        assert req.method == "POST"
        if path == "/git/trees":
            assert {x["path"]:x["content"] for x in body["tree"]} == self.export.files
            data = {"sha":self.export.tree}
        elif path == "/git/commits":
            assert body["parents"] == [self.base] and body["tree"] == self.export.tree
            data = {"sha":"b"*40}
        elif path == "/git/refs":
            assert self.head is None and body["ref"].startswith("refs/heads/dii/fix-")
            self.head = body["sha"]
            data = {}
        elif path == "/pulls":
            assert body["draft"] and body["base"] == "main"
            data = {"draft":True, "number":7, "state":"open",
                    "base":{"repo":{"id":123}, "ref":"main", "sha":self.base},
                    "head":{"repo":{"id":123}, "ref":body["head"], "sha":self.head}}
            self.prs.append(data)
            if self.timeout:
                raise httpx.ReadTimeout("Lost response after create", request=req)
        else:
            raise AssertionError(path)
        return httpx.Response(201, json=data)


class PublicationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.proposal = remediate("shop")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.config = root / "destination.json"
        self.config.write_text(json.dumps(TARGET))
        self.enterContext(patch.dict(os.environ, DII_DEMO_CONFIG=str(self.config)))
        self.client = self.enterContext(TestClient(create_app(str(root / "test.sqlite"), workers=0)))
        self.store = self.client.app.state.store
        with self.store.transaction():
            iid = self.store.incident(catalog()[0])["incident_id"]
            self.pid = self.store.enqueue(iid, {}, kind="proposal")["proposal_id"]
            self.store.finish(self.store.load(self.pid), "ready_for_review", proposal=self.proposal)
        self.path = "/v1/proposals/" + self.pid
        self.body = {"proposal_hash":self.proposal["id"], "destination_hash":fingerprint(TARGET)}

    def approve(self, actor="Demo reviewer"):
        response = self.client.post(self.path + "/decisions", headers={"Idempotency-Key":"approve"},
                                    json=dict(self.body, actor=actor, decision="approve"))
        self.assertEqual(response.status_code, 200, response.text)

    def request(self, key):
        return self.client.post(self.path + "/draft-pr", headers={"Idempotency-Key":key}, json=self.body)

    def test_double_click_and_lost_response(self):
        self.assertEqual(self.request("before").status_code, 409)
        self.approve()
        with ThreadPoolExecutor(2) as pool:
            responses = list(pool.map(self.request, ("one","two")))
        self.assertEqual([r.status_code for r in responses], [202,202])
        self.assertEqual(responses[0].json(), responses[1].json())
        fake = GitHub(build_export(self.store.read(self.pid)))
        fake.timeout = True
        with httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(fake.request)) as api:
            for _ in range(2):
                result = publish(self.store, self.pid, self.proposal["id"], api)
                self.assertEqual(result, "https://github.com/demo/incident-fixture/pull/7")
        self.assertEqual(fake.posts, ["/git/trees","/git/commits","/git/refs","/pulls"])
        self.assertEqual(self.client.get(self.path).json()["state"], "published")
        events = self.store.events(self.pid, 0)[0]
        self.assertEqual(sum(e["kind"] == "publishing" for e in events), 1)
        self.assertEqual(sum(e["kind"] == "published" for e in events), 1)

    def test_changed_remote_base(self):
        self.approve()
        self.request("submit")
        fake = GitHub(build_export(self.store.read(self.pid)))
        fake.base = "c"*40
        with (
            httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(fake.request)) as api,
            self.assertRaises(Stale),
        ):
            publish(self.store, self.pid, self.proposal["id"], api)
        self.assertEqual(fake.posts, [])
        self.assertEqual(self.store.read(self.pid)["state"], "stale")

    def test_config_changed_or_missing_preserves_local_export(self):
        self.approve()
        self.config.write_text(json.dumps(dict(TARGET, repository="other/demo")))
        self.assertEqual(self.request("wrong").status_code, 409)
        self.config.unlink()
        self.assertEqual(self.request("missing").status_code, 409)
        self.assertEqual(self.client.get(self.path + "/patch").status_code, 200)

    def test_wrong_actor_and_tampered_paths(self):
        self.approve("Different reviewer")
        self.assertEqual(self.request("submit").status_code, 409)
        item = deepcopy(self.store.read(self.pid))
        item["proposal"]["tests"]["../hooks/unsafe.sql"] = "select 1"
        with self.assertRaises(Conflict):
            build_export(item)
        proposal = item["proposal"]
        proposal["test_hash"] = fingerprint(proposal["tests"])
        proposal["id"] = fingerprint({k:v for k,v in proposal.items() if k != "id"})
        item["decision"]["proposal_hash"] = proposal["id"]
        with self.assertRaises(Conflict):
            build_export(item)
