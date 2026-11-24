---
name: build-erp-connectors
description: Build and verify an independently deployed ERP connector using ERPConnectorBase and the canonical ERP API contract.
---

# Build an ERP connector

Read the [connector authoring guide](references/build-a-connector.md) and its linked ERP wire contract. Check which endpoints are implemented and which lifecycle changes are proposed before changing a caller.

Use the Base Python package for registration, manifests and guarded migration jobs. Use the Base browser package for the embedded configuration frame and its release-scoped transport. Preserve the connector's stable key, release identities, table ownership and migration history. Extend provider adapters and user-facing configuration in the provider repository. Use the [workflow example](examples/connector.yaml) for a new service.

Run the shared package tests, connector suites and a local ERP integration on the expected ready MetaTables SQLite DataSource. Verify registration replay, access and a representative provider workflow. Obtain separate approval for any platform rollout.
