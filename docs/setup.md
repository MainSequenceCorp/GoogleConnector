# Set up Google Workspace


## Before you start

You need access to the Google Cloud project and the Main Sequence Environment that will run the integration. A Workspace administrator may need to approve the OAuth app for your organization. Each user signs in to their own Google account to grant access.

## Steps

1. Provision GoogleConnector with the approved CRM and ERP Settings bindings for the Environment.
2. In Google Cloud, enable the People API, Gmail API or Google Calendar API for the features you plan to use. Create a Web OAuth client and register the exact callback on GoogleConnector, including the final slash. The hosted callback path is `/integrations/google-workspace/oauth/callback/`.
3. Configure the approved Google OAuth scopes and audience. Gmail read access is a restricted scope. Complete the applicable Google review and Workspace administrator approval for the intended audience.
4. Provision the Web client ID, secret and redirect in GoogleConnector's encrypted OAuth client table using the connector's operator procedure.
5. In ERP **Settings → Connectors**, turn on the Google Workspace installation. Have a test user grant access in Google and check the matching review page.

## Expected result

Users can open Google Workspace with **Configure**, grant the required scope and submit selected records to CRM.

## If something goes wrong

- Check the exact registered redirect when Google reports a redirect mismatch.
- If Gmail is blocked, check the app audience, Workspace controls and approval for Gmail read access.
- A user who granted Calendar event access can enter `primary` or a known calendar ID if calendar-list permission is unavailable.

[Google OAuth web server guide](https://developers.google.com/identity/protocols/oauth2/web-server).

For the exact provisioning command and local variables, see the [operator runbook](../README.md#local-google-workspace).

## Use the configuration site

In **Settings → Connectors**, select **Configure** on Google Workspace. Select **Connect Google Workspace** and **Authorize Google in a new tab**. Return to the same configuration and grant access to the features you want to use.

Choose the source and its search or calendar settings. Select **Review available records**, then **Submit to CRM for review** on a person or event. Continue in **CRM → Submitted records**. Use the mailbox controls for individual messages. You decide which content to submit. Select **Disconnect Google Workspace** to end the account connection. Retry a pending disconnect from the account screen.

## Connector-owned OAuth client credentials

Store the Google Web OAuth client ID, encrypted client secret and exact
registered redirect URI in the connector's private `oauth_client` MetaTable.
Encrypt both credential fields at rest. This follows Alpaca's pattern of
application-encrypted credential columns with a separate encryption key. The
connector alone loads the credential row for its verified Environment and
installation. The Google credential values live in this table. Encryption
key material is provisioned separately and has no Google OAuth authority.
[Alpaca ADR 0017](https://github.com/mainsequence-projects/alpaca-connectors/blob/1993b5568b977b13d49c1d22e66b84b993df24c0/docs/adrs/0017_encrypted_account_credentials.md)

Personal grants and short-lived OAuth attempts retain their own tables and
lifecycle. Settings manages whether a user may connect and use the integration.
Its responses and the connector's browser routes expose status and granted
capabilities only. Provision a client row through the connector's operator
command, which keeps plaintext out of arguments, logs and source control.
The first implementation keeps the client immutable for an installation.
Changing OAuth client identity requires closing existing grants before
activating a separately provisioned installation.

The local live consent verification provisioned the previously registered
OAuth client in an isolated connector table. The connector listener handled
its exact callback URI. Authorized cutover must verify the final registered
redirect and provision the connector row through governed storage. Routine
connector startup loads the private registration. CRM no longer loads
Google OAuth credentials. The old OAuth schema is migration-only, outside the CRM
runtime catalog. CRM serves one authenticated grant-fence route for the connector.
