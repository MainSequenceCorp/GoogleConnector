# Set up Google Workspace


## Before you start

You need access to the Google Cloud project and the Main Sequence Environment that will run the integration. A Workspace administrator may need to approve the OAuth app for your organization. Each user signs in to their own Google account to grant access.

## Steps

1. Provision the connector installation and the approved CRM and ERP Settings bindings in the Environment. Configure the installation UID, CRM release and workload UIDs, and ERP Settings release UID on GoogleConnector.
2. In Google Cloud, enable the People API, Gmail API and Google Calendar API. Create a Web OAuth client and register the exact callback on GoogleConnector, including the final slash. The hosted callback path is `/integrations/google-workspace/oauth/callback/`.
3. Configure the approved Google OAuth scopes and audience. Gmail read access is a restricted scope. Complete the applicable Google review and Workspace administrator approval for the intended audience.
4. Provision the Web client ID, secret and redirect in GoogleConnector's encrypted OAuth client table using the connector's operator procedure. The API needs access to the installation's `GOOGLE_CONNECTOR_DATA_KEY` encryption keyring.
5. In ERP **Settings → Connectors**, turn on the Google Workspace installation. Have a test user grant access in Google and finish a review in the connector.

## Expected result

Users can open Google Workspace with **Configure**, connect one Google account, review the selected Google record and confirm its CRM destination inside the connector.

## If something goes wrong

- Check the exact registered redirect when Google reports a redirect mismatch.
- If Gmail is blocked, check the app audience, Workspace controls and approval for Gmail read access.
- With Calendar event access alone, the connector shows the primary calendar. Calendar-list access lets the user choose another calendar by name.

[Google OAuth web server guide](https://developers.google.com/identity/protocols/oauth2/web-server).

For the exact provisioning command and local variables, see the [operator runbook](../README.md#local-google-workspace).

## Use the configuration site

In **Connectors**, open **Configure** on Google Workspace. Select **Connect Google account** to approve read-only access to Contacts, calendars and events, and Gmail in one visit to Google. If you connected before and approved only some permissions, select **Update Google access** and use the same Google account. When the browser blocks the Google tab, use **Authorize Google in a new tab**.

**Account** opens first and shows the connection and its read permissions. Select **Contacts** to load your saved Google contacts. Search by name, email address or phone number and select a person's name to view their Google details. If you have Directory write access and the People import workflow is enabled, **Add to People** saves the person in the Business Directory. If a Directory person shares the name, email address or phone number, select that person or explicitly add a different person. Repeat imports recognize a previously added person. Browsing a contact makes no changes.

**Calendar** shows recent events from the selected calendar. **Gmail** shows recent messages. Review a message, choose its CRM contact and select **Publish email to shared CRM readers** to share it. Use **Account** to check read permissions or disconnect.

Under **Email imports**, open **Import settings** and choose your connected Main Sequence subscription, model and thinking level. Save the selection, open **Manage** beside the ERP workflow, and approve Inbox or Sent. Each stream has its own start date, PDF permission and daily switch. A change of subscription requires fresh approval and preserves your checkpoint and pending reviews.

The hosted picker reads your signed-in Main Sequence provider catalog. In the platform Access panel, grant the mailbox worker the **user** policy on your chosen credential for daily imports. For manual checks, grant the Google Workspace API the same policy. Each executing workload also needs access to the designated email extraction Agent. A unique credential name within the worker’s accessible configurations allows the platform to select the intended account. The connector verifies the resulting credential UID before submitting email content.

Operators configure a dedicated, tool-free Main Sequence Agent in the target Environment and set `GOOGLE_MAIL_AGENT_UID` on the connector API and mailbox worker. Grant the API and worker use of this Agent. Provision this setting for production after validating two isolated test mailboxes on the hosted runtime. The daily orchestrator needs runner access to the worker. The workflow declares the Job and API resource policies. The platform session owner, an administrator of the same Organization, and platform superusers can read Agent session history. History includes submitted content and model output, including partial runs. The connector sets no automatic deletion interval. History persists until platform deletion. Confirm the retention and access arrangements with mailbox owners before enrollment.


### Use Gmail labels for email imports

In **Email imports**, select **Label rules**, choose **Inbox** or **Sent**, then **Add rule**. Choose an existing Gmail label and the ERP concepts it applies to. **Suggest concepts** gives the subject classifier a hint. **Route directly** lets a matching message reach one eligible extractor even when its subject is vague. Choose **Save rules** to apply the settings to future checks. To return to subject-only classification, remove all rules and save.

The same rules apply to **Check now** and daily imports. Each destination still needs its own enrollment. Gmail filters can apply your labels automatically. An incoming message archived by a Gmail filter is outside the Inbox import.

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
