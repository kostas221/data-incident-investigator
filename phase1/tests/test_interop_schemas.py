"""Verify exported artifacts against pinned, local upstream schemas."""

import json
import tempfile
import unittest
from hashlib import sha256
from pathlib import Path

import yaml
from jsonschema.exceptions import ValidationError
from jsonschema.validators import validator_for
from referencing import Registry, Resource

from tests.test_service import client, submit

SCHEMAS = Path(__file__).with_name("schemas")
HASHES = {
    "odcs-3.1-schema.json": "2cb7dd6fe43344d2233e0406438622681dc3ebadcf8f0d606a15b40c8f6752c0",
    "odcs-3.2-schema.json": "edb41f33ec46e84780e99872ab2bd67f074959d2bf3e9c9fc54e61f8982b0d93",
    "ol-schema.json": "04d96b4985ca32470c7f9d73163da76678fb160bc8d80cbbc5abf312e9537466",
    "ol-base.json": "69f68bee00b9beac88a87059c0102410e7bb05f3f43c46d02a0409831eceb0d2",
}


class ExportSchemas(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        schemas = {}
        registry = Registry()
        for name, checksum in HASHES.items():
            data = (SCHEMAS / name).read_bytes()
            if sha256(data).hexdigest() != checksum:
                raise ValueError(f"Unexpected content for pinned schema {name}")
            schema = schemas[name] = json.loads(data)
            validator_for(schema).check_schema(schema)
            if "$id" in schema:
                registry = registry.with_resource(
                    schema["$id"], Resource.from_contents(schema)
                )
        cls.validators = {
            name: validator_for(schema)(schema, registry=registry)
            for name, schema in schemas.items()
        }

    def test_dashboard_exports_from_both_registered_projects(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            client(Path(tmp) / "exports.sqlite") as api,
        ):
            for preset in ("shop", "invoices-b01"):
                with self.subTest(preset=preset):
                    run = submit(api, preset)
                    self.assertIn("event: complete", api.get(run + "/events").text)
                    contract = api.get(run + "/exports/odcs")
                    self.assertEqual(contract.status_code, 200)
                    document = yaml.safe_load(contract.content)
                    self.assertEqual(document["apiVersion"], "v3.1.0")
                    odcs = self.validators["odcs-3.1-schema.json"]
                    odcs.validate(document)
                    with self.assertRaises(ValidationError):
                        odcs.validate({k: v for k, v in document.items() if k != "id"})
                    lineage = api.get(run + "/exports/openlineage")
                    self.assertEqual(lineage.status_code, 200)
                    facet = lineage.json()["facets"]["columnLineage"]
                    validator = self.validators["ol-schema.json"]
                    self.assertEqual(facet["_schemaURL"], validator.schema["$id"])
                    self.assertTrue(facet["fields"])
                    validator.validate({"columnLineage": facet})
                    with self.assertRaises(ValidationError):
                        validator.validate(
                            {
                                "columnLineage": {
                                    k: v for k, v in facet.items() if k != "_producer"
                                }
                            }
                        )

    def test_odcs_32_acceptance_and_version_boundary(self):
        # A schema fixture for future imports. The service still exports ODCS v3.1.
        document = {
            "version": "1.0.0",
            "apiVersion": "v3.2.0",
            "kind": "DataContract",
            "id": "test-contract",
            "status": "active",
            "context": {"instructions": "Invoice amounts are expressed in cents."},
        }
        self.validators["odcs-3.2-schema.json"].validate(document)
        with self.assertRaises(ValidationError):
            self.validators["odcs-3.1-schema.json"].validate(document)
