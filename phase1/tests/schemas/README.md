# Pinned interoperability schemas

The test suite verifies each upstream file against its SHA-256 in
`test_interop_schemas.py` and resolves the OpenLineage reference locally.
To update a schema, replace the upstream bytes, update the checksum and run
the export tests for both presets.

| File | Version and upstream source |
|---|---|
| `odcs-3.1-schema.json` | [ODCS v3.1.0](https://raw.githubusercontent.com/bitol-io/open-data-contract-standard/v3.1.0/schema/odcs-json-schema-latest.json) |
| `odcs-3.2-schema.json` | [ODCS v3.2.0](https://raw.githubusercontent.com/bitol-io/open-data-contract-standard/v3.2.0/schema/odcs-json-schema-latest.json) |
| `ol-schema.json` | [ColumnLineageDatasetFacet 1-2-0](https://openlineage.io/spec/facets/1-2-0/ColumnLineageDatasetFacet.json) |
| `ol-base.json` | [OpenLineage 2-0-2](https://openlineage.io/spec/2-0-2/OpenLineage.json) |

Upstream licensing is included in `LICENSE-ODCS.txt` and `LICENSE-OpenLineage.txt`.
