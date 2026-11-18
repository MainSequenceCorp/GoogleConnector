# ADR 0001 · Store the Google OAuth registration in private MetaTables

**Status** Implemented locally for Contacts, Calendar, and Gmail.
The ERP extraction ADR tracks provider verification and hosted rollout.

## Decision

The GoogleConnector owns the OAuth application registration and the personal
Google Workspace grants. Keep one private registration for each verified
Environment and connector installation. Its client identifier and client
secret occupy MetaTables `EncryptedString` columns. The registration also
carries the exact callback URI approved for that client. MetaTables, raw SQL,
the database and readers without the connector keyring see only encryption
envelopes. The connector decrypts those values in process to configure the
Google OAuth exchange. It exposes connection summaries and reviewed claims.

The installed pattern follows the [Alpaca connector credential decision](https://github.com/mainsequence-projects/alpaca-connectors/blob/1993b5568b977b13d49c1d22e66b84b993df24c0/docs/adrs/0017_encrypted_account_credentials.md).
The connector application keyring is distinct from provider credentials.
The local launcher obtains local key material from its approved runtime
configuration. Hosted MetaTables encryption uses `GOOGLE_CONNECTOR_DATA_KEY`
as the application keyring, under explicit value-reader access. Keep
provider client values in the private registration. Only the keyring belongs
to the separate key store. Preview claims derive a separate encryption key.

Revision `0002` adds the registration to the connector's private namespace.
The local provisioning command validates the configured local SQLite
DataSource and inserts the approved registration for the exact loopback
callback from standard input. GoogleConnector's initial branch is `main`
in the Main Sequence Production Environment. The isolated local DataSource
is the pre-deployment verification target. The running API always loads that row. A missing, unreadable, or
malformed row fails startup. Provisioning is create-only. A replacement
client requires a separately configured installation and closure of active
grants before switching the workflow.

## Personal grants and destination ownership

Each actor consents using authorization code exchange with PKCE, a one-time
state value, a verified OpenID Connect ID token, and the Google read scopes
for the approved Settings binding. Revision `0003` records the binding on
each authorization attempt and the Google scopes verified in the token
response. The existing Contacts grants retain their original scope. The connector keeps encrypted pending consent and refresh grants
in separate tables. A successful Google callback makes the attempt ready
for the same verified ERP actor to complete through Settings. The OAuth
registration is paired with the person's verified grant and the current
Settings decision before every Google workflow read.

Connector policy comes from shared ERP Settings. A connection generation is
recorded with the exact CRM destination before opening a destination fence.
The connector issues commit claims after verified acknowledgement and
binds them to the approval purpose, person, connection generation,
installation, and reviewed candidate. CRM owns a fence per binding and its governed Contact, Interaction, email,
provenance, and audit writes. Disconnect closes source admission,
resumes durable destination closure with idempotent retries, and reports
provider revocation separately. A newer grant cannot revive an older claim.
A same-account scope addition preserves the current generation only if the
new verified scopes retain all previously granted workflow permissions.
Gmail release reads require an Ed25519 proof of the actor, workflow, exact
request and grant. Sync also checks CRM's current selected-thread version
before body retrieval.

Google revokes an account's grants across clients in the same Google Cloud
project. While Gmail and Calendar use the existing CRM grant, give the
hosted Contacts pilot a registration in a separately verified Google Cloud
project. A coordinated cutover of all capabilities can move the existing
registration under one connector-owned grant authority.
[Google OAuth token revocation](https://developers.google.com/identity/protocols/oauth2/web-server#tokenrevoke)

For the ERP contract and cutover requirements, see ADR 0002 and ADR 0003
in the CRM API repository.
