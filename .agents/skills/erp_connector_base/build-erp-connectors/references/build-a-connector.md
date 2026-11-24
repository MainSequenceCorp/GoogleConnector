# Build an ERP connector

A connector is an independently released provider application. It owns provider calls, accounts, credentials, consent, evidence normalization, and its configuration UI. The ERP API owns installation policy and the business records it accepts. Start with its versioned wire contract. [ERP connector contract](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/docs/crm/api/connector-contract.md)

## Choose the boundary

Add an adapter to an existing connector when the new source shares its workflow and release lifecycle. A new bank statement format belongs in BankingConnectors. For an independently operated provider, give it a stable connector key, FastAPI release and embedded Static Site. Reuse the existing ERP intake operation when its permissions, review and write semantics fit. A new business operation belongs in its owning ERP module.

## Implement the API

Install the versioned Python package from `packages/python`. Use `connector_manifest(key, capabilities, **extensions)` from `erp_connector_base.manifest` for the response to `GET /api/connector/v1/manifest/`. Each capability declares its supported operations and any query and result schemas. Bind the connector's routes, release identity, actor and Environment using the installed Main Sequence SDK. The manifest describes the implementation. ERP admission decides who may use a workflow.

Check current ERP admission and the provider grant before a source read. Bind any review claim to its actor, purpose, destination, installation and grant generation. Recheck those constraints at redemption. Send selected evidence to the ERP intake endpoint for the admitted workflow. The ERP module resolves matches, authorizes the selected action and commits its records, provenance and audit. For a grant that can authorize a write, persist disconnect progress, fence the original destination generation and retry pending cleanup after a restart. Choose the provider's consent and revocation mechanism inside the connector. File sources can have a different account lifecycle from OAuth sources.

Use the connector's own MetaTables namespace and migration provider for private state. Keep model definitions, applied revisions, encryption keys, provider credentials and connection identifiers in the owning connector. Local writes must verify a ready SQLite runtime and its expected UID through `require_local_source(expected_uid)`. Deployment jobs may call `migrate_hosted(provider, source_setting)` on the active verified hosted DataSource.

## Mount the configuration site

Keep the Vite application with the connector API. Import `mountConnector` from `@dev-mainsequence/erp-connector-base` and supply the root element, configuration component, label, development flag, local host origin and Command Center origin. ERP renders `ConnectorWindow` from the `./window` export around the frame. `mountConnector` provides the themed page, title and bordered content surface. Set `pageTitle` when the view needs a more specific title than its connector label. Return the settings, sections or lists from `Configuration`. The component receives a scoped iframe client. Use `connectorRequest(client, apiReleaseUid, development)` from the package's `./transport` export for `/api/connector/v1/` calls. Use `connectorViteConfig(command, apiPort, sitePort)` from `./vite` for the loopback proxy. The site build binds its own API release with `VITE_CONNECTOR_FASTAPI_RELEASE_UID`.

The ERP host launches and attaches the configuration frame. The child verifies the top window, applies its theme and locale, and obtains delegated credentials from Command Center. Configure the exact approved ERP parent origin for the child release. Expose public callback paths only when the provider requires them. Keep provider setup and troubleshooting in the connector's own guide.

## Register a deployment

Start from the [workflow example](../examples/connector.yaml). Choose concrete resource keys and names in the connector repository. Its workflow builds an image, applies any private migrations, deploys the API and site, and runs a final registration job after the required releases succeed. Include a deployed Agent in those dependencies if the connector declares one. Keep the workflow and its release identities with that connector.

The job entrypoint calls `publish_deployment(connector_key, site_name)` from `erp_connector_base.registration`. The client reads the injected JobRun and branch context, verifies the current site, resolves the ERP API on the same Environment, and reports the active revision. It publishes a valid site before optional references. For `ERP_CONNECTOR_MCP_RESOURCE_RELEASE_UID` and `ERP_CONNECTOR_AGENT_UID`, an unset value preserves the current reference and `withdraw` explicitly clears it. A failed optional update leaves the registered site available. Re-run against current deployment metadata after resolving a conflict. ERP checks the publisher and controls the installation switch.

## Install and verify a release

To join the ERP development launcher, export `development`, `createCredentials()` and `environment(context)` from the connector's `scripts/erp-local.mjs`. The development descriptor supplies its API entrypoint, migration command and distinct loopback API/site ports. Generate only that connector's fixture identities and keys. Return the environment for each process separately so private provider keys stay in the connector. ERP's `config/erp/local-checkouts.json` maps a local checkout to fixture release IDs and workflow bindings for integration tests. Hosted installations enter the catalog through verified publication.

This registration job supplies the connector key and the deployed site's name.

```python
from erp_connector_base.registration import publish_deployment

if __name__ == "__main__":
    publish_deployment("example", "Example configuration")
```

Each connector pins the Python wheel and npm tarball from the same Base release in its dependency manifests and locks. Google and Banking carry these small artifacts in `vendor/` so a clean connector checkout can build independently. Build and update both artifacts together when changing Base. Give changed artifacts a new version.

Run the shared tests and the connector's own tests. Verify registration, identical replay, optional references, unauthorized callers and stale versions against ERP. Run the embedded site under the ERP host, check its paired API target, and verify a denied or closed frame. Exercise an admitted and denied actor, provider setup, a reviewed business operation and disconnect. For claim-based intake, exercise a stale claim and a concurrent disconnect. Verify that updating one connector preserves the installation switch while ERP and the other connector stay on their previous artifacts.

Use disposable fixtures and verify the local MetaTables mode, ready SQLite bootstrap and expected DataSource before writes. Platform deployment or a triggering push or tag requires explicit approval after local verification.

The [proposed connection and job lifecycle](proposed-connection-lifecycle.md) tracks the reserved connection entrypoint separately from the implemented interface.
