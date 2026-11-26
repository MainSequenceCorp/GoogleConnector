# Google Workspace connector

This connector owns Google Workspace consent and the Google API reads for
Contacts, Calendar, and Gmail under ERP ADRs 0002 and 0003. It issues
purpose-bound review claims and validates the active grant before reads.
GoogleConnector owns Google record review. Business Directory owns people added from Contacts. CRM authorizes meeting, correspondent and email imports and stores shared history. [Connector ADR 0001](docs/adr/0001-connector-owned-oauth.md)
describes the OAuth registration and its encryption boundary.

[ADR 0003](docs/adr/0003-connector-owned-google-record-review.md) moves Google import review into this connector and describes the cutover from CRM’s Submitted records page.

## Email imports

Mailbox owners can import invoices and Purchasing documents from selected Inbox and Sent streams. Under **Google Workspace → Configure → Email imports → Import settings**, each owner chooses their Main Sequence subscription, model and thinking level. The daily UTC Job launches one worker per due owner. Each worker checks the owner’s Gmail grant and sends subject classification and typed extraction to sessions bound to the approved credential UID. [Email import setup](docs/setup.md#use-the-configuration-site)

Mailbox owners can open **Google Workspace → Configure → Label rules** to map existing Gmail labels to ERP concepts separately for Inbox and Sent. A rule can suggest concepts to the subject classifier or route directly to one eligible extractor. Unmapped mail continues through subject classification. [Mailbox owner label rules](docs/adr/0005-mailbox-owner-label-routing.md)

The worker and orchestrator use the existing Main Sequence SDK. [Mailbox worker authorization and scheduling](docs/adr/0006-use-platform-models-for-mail-imports.md)

## Connector development

For connector development, run `uv run --locked erp-connector-base copy-skills --path .` after updating the Base dependency. Project agents use the [connector-building skill](.agents/skills/erp_connector_base/build-erp-connectors/SKILL.md) and its bundled references.

## Configuration site

In ERP, open **Settings → Connectors → Google Workspace → Configure**. ERP opens a modal containing the Vite site built from this repository. The site uses its own FastAPI release and receives its delegated credential directly from Command Center. Closing the modal returns to ERP.

Build the site at the repository root with `npm ci` and `npm run build`. The ERP local launcher starts both the site and its API. In local development the site's Vite proxy forwards `/api/connector/` to its own FastAPI at `http://127.0.0.1:38801`. The setup instructions below apply to that API.

## Local Google Workspace

The checkout targets GoogleConnector's `main` branch in the Main Sequence
Production Environment. For pre-deployment verification, run GoogleConnector,
ERP Settings and CRM against the same isolated MetaTables local SQLite DataSource. Configure these variables
before running the migration, OAuth registration, or launcher.

| Variable | Local value |
| --- | --- |
| `ERP_USER_PREFERENCES_DATA_SOURCE_UID` | The verified ready SQLite DataSource UID. |
| `ERP_USER_PREFERENCES_LOCAL_SCOPE_UID` | The ERP Settings local Environment UID. Defaults to the DataSource UID. |
| `ERP_GOOGLE_CONTACTS_LOCAL_ENABLED` | `1` to select the explicit loopback launcher. |
| `ERP_GOOGLE_CONTACTS_INSTALLATION_UID` | Same installation UUID as ERP Settings and CRM. |
| `ERP_GOOGLE_CONTACTS_CONNECTOR_RELEASE_UID`, `ERP_GOOGLE_CONTACTS_CRM_RELEASE_UID` | The configured connector and CRM target UUIDs used throughout the pilot. |
| `ERP_GOOGLE_CONTACTS_CRM_LOCAL_ORIGIN`, `ERP_GOOGLE_CONTACTS_SETTINGS_LOCAL_ORIGIN` | Exact loopback HTTP origins of the two local peers. |
| `ERP_GOOGLE_CONTACTS_LOCAL_TOKEN` | The independently generated local peer token shared with those two peers. |
| `ERP_GOOGLE_CONNECTOR_REQUEST_PUBLIC_KEY` | PEM Ed25519 public key for the CRM release's signed Gmail requests. Store the matching private key in the CRM runtime. |
| `GOOGLE_CONNECTOR_ENCRYPTION_KEY` | Local runtime key material, 32 bytes encoded in URL-safe base64. Keep it stable for this private test DataSource. |

Run the migration explicitly. The local provisioning command reads one
JSON object from standard input with `client_id`, `client_secret` and
`redirect_uri` fields. Supply the approved registration with a registered loopback callback from a
private input source. The command inserts one immutable row for the
installation and prints only the outcome.

```sh
uv sync --locked
.venv/bin/python -m src.oauth_migrate
.venv/bin/python -m src.oauth_provision < /path/to/private-google-oauth.json
.venv/bin/python -m uvicorn api.app.local:app --host 127.0.0.1 --port 38801 --no-access-log
```

Use the port and path registered in Google Cloud for the OAuth client. The
existing registration stored in Production was verified to accept
`http://127.0.0.1:38641/extensions/google/oauth/callback/`. The supported callback is
`/integrations/google-workspace/oauth/callback/`. A local launcher can also
receive an already registered `/extensions/google/oauth/callback/` URI
on its own port. Google checks the exact redirect URI. When using port
38641 for GoogleConnector, start the CRM destination on a separate port. The
CRM Base-adoption launcher accepts `--port 38640`. Point
`ERP_GOOGLE_CONTACTS_CRM_LOCAL_ORIGIN` and the ERP Vite
`CRM_LOCAL_API_ORIGIN` at the CRM listener.
[Google OAuth web server guide](https://developers.google.com/identity/protocols/oauth2/web-server)

In ERP **Connectors → Google Workspace**, **Connect Google account** opens one consent
request for read-only access to saved contacts, Gmail messages, calendar lists and events.
**Update Google access** adds permissions to an existing connection in one visit to Google.
The connector records the permissions Google actually granted. ERP checks the user's
workflow permissions when reading or importing data.

A Google account has one shared consent grant per connector installation.
Disconnect closes all of that grant's CRM fences before Google revocation.
Settings reports pending and offers retry if CRM is unavailable. Retry resumes
the same saved closure after a service restart.

Gmail review and publication use message IDs, exact CRM context, audience, and
content fingerprints. The connector verifies a short-lived CRM workload
signature on each read. Sync also checks the current CRM enrollment before
retrieving the selected thread's eligible message bodies. The connector's API
never returns raw Google credential material.


## ERP deployment registration

The hosted image builds third-party packages from `requirements.txt` and loads
the private connector and mail contract wheels from `vendor/` at runtime.
Regenerate `requirements.txt` with the command in its header after changing dependencies.

The registration Job reports its own site release, revision and origin to ERP after the site deploys. ERP upserts this connector's catalog entry. Each scheduled worker reads its own run's startup state. The connector API checks its signed workload identity against the running Job before returning readiness.

Every push to `main` starts the Production deployment. Push from a GitHub account linked to a Main Sequence member who can grant the workflow access to MetaTables and MainSequenceCRMAPI.

The MetaTables migration Job reconciles `data_writer` on `erp-connector-google-workspace` for workloads on its own repository branch after it finalizes the table catalog. This covers the Google API's catalog checks and runtime reads and writes. The API deployment and worker readiness checks follow that migration.

Main Sequence DevTools configures a repository deploy key that GitHub attributes to the management bot. Check the default SSH identity with `ssh -T git@github.com`. If it is the linked account, publish the approved commit with `git -c core.sshCommand=ssh push origin main`.

Before pushing, verify that the serving ERP API accepts `job_run_uid` on the connector deployment endpoint. Check that the workflow for the pushed commit completed the migration, API and site deployments, ERP registration, and both worker checks.

The local `jobs/register_connector.py` publishes the verified Google Workspace configuration site after this repository's API and site deploy. Existing keys, releases and migration providers belong to this repository. The [connector authoring guide](https://github.com/MainSequenceCorp/ERPConnectorBase/blob/main/docs/build-a-connector.md) documents the shared registration protocol and package build. See [provider setup](docs/setup.md) for account configuration.

## Verification

```sh
.venv/bin/python -m unittest discover -s tests
```

The fixture app under `tests/` provides a bounded mock Google People
response for compatibility checks. The end-to-end local runner in the CRM API
checkout exercises the Settings, connector, and CRM APIs with MetaTables SQLite. Its provider fixture exchanges
a code, verifies a signed test ID token, and exercises Google refresh and
revoke handling. Live Google consent requires an approved registration with the exact
loopback callback and a Google account that can authorize the selected Google APIs.
