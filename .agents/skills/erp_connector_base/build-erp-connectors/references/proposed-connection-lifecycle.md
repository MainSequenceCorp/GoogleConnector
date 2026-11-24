# Proposed connection and job lifecycle

Status is proposed. ERP's installation switch exists. Connector-wide connection creation, API revision registration and job fencing still require coordinated implementation and tests. Use the [implemented ERP contract](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/docs/crm/api/connector-contract.md) for current integrations.

## Starting a connection

The proposed reserved route is `POST /connect` on the connector API. The configuration site would send a `request_uid` and a requested `scope` of `person` or `organization`. Derive the actual principal and Environment from verified request identity. Require organization-level authority for organization scope. Look up the current installation admission, then create or resume a connection keyed to the installation and principal. Return its UID and state. Identical retries resume the same operation. A denied caller receives 403 and an off installation returns 409 with `connector_disabled`.

The current shared browser transport and local Vite proxy accept versioned connector paths. Supporting the reserved root route also requires an explicit transport and proxy change, compatible with existing sites. Google and Banking continue to expose their existing provider setup routes.

## Admission, callbacks and background work

A provider connection owns its own consent generation. A future installation activation generation would additionally fence work across OFF, ON, and API replacement. A job or session records its installation, admitted generation and verified principal. Check admission before enqueue, claim and execution, again before an external effect, and in the destination's transaction before recording ERP data.

Persist pending closure and cleanup so a restart or failed notification can be retried. Owner-authorized disconnect and revocation can proceed while intake is off. Leave saved ERP records and existing provider consent available for authorized cleanup. Record an external effect that already succeeded before retrying. Resumption after ON requires fresh admission, grant and idempotency checks.

Verify personal and organization authorization, concurrent retries, both orders of OFF versus commit, stale callbacks and claims, replacement API identity, cleanup failure, restart and OFF followed by ON. The [ERP lifecycle decision](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/engineering/architecture/adr/0009-connector-activation-and-connection.md) owns the proposed behavior visible at the ERP boundary.
