# ADR 0003 · Review Google imports inside GoogleConnector

**Status** Implemented locally · 23 November 2026. Hosted cutover pending.

## Decision

A person who starts a Google import can finish it inside **Google Workspace → Configure**. GoogleConnector owns selection, private evidence, matching questions, corrections, dismissal and progress. ERP Settings owns the installation switch and launches the connector. The destination module owns its records, authorizes lookups and inserts, and records provenance and audit. This decision replaces the Google review assignment in ERP ADR 0003 and extends the connector’s mail review model to four manual workflows. [Google extraction decision](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/engineering/architecture/adr/0003-google-workspace-connector-extraction.md) · [ERP application boundaries](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/engineering/architecture/adr/0009-connector-activation-and-connection.md) · [GoogleConnector mail ADR](0002-email-to-erp-concepts.md)

Before this change, GoogleConnector posted selected records to ERP. CRM’s **Submitted records** page used ten-minute receipts to finish the import. For a selected email, ERP received the body before the person chose a Contact. The implementation now uses the same typed `ReviewRecord`, encrypted `MailWork` storage and versioned review operations as Inbox and Sent imports. [Source selection](../../web/SourceReview.tsx) · [Manual imports](../../src/manual_import.py) · [Connector review UI](../../web/ManualReviews.tsx) · [Connector review model](../../src/mail_review.py)

### Directory people · 24 November 2026

Account opens first. A source tab reads its records when selected. The Contacts tab uses the Directory's `base.people-import` workflow to browse and add people. The installation can grant Directory readers access to browse and Directory writers access to add. The connector checks the selected Google account and the signed contact data. The Directory checks for an existing person by name, email address or phone number before inserting. A matching record requires an explicit choice. A saved choice recognizes the same Google contact on subsequent imports, including after a Directory rename. The Directory record and its CRM profiles are independent.

## Decisions the person makes in the connector

| Selection | Connector interaction | Permitted ERP effect |
| --- | --- | --- |
| Google Contact | Browse Google details. Select **Add to People** to copy this contact into Business Directory. Choose among matching people when prompted. | Create a Base Person or recognize the selected existing person. |
| Gmail correspondent | Review the correspondent as a CRM Contact. | Create or link the CRM Contact. Email publication requires its own decision. |
| Calendar event | Review the proposed meeting and select participants where needed. An existing Interaction can be selected as a match. | Insert an Interaction or its missing source association. A later Google edit may surface a discrepancy. Editing the existing Interaction remains an ordinary CRM action. |
| Individual Gmail message | Preview the exact message, choose its Contact and permitted CRM context, and explicitly confirm publication to shared CRM readers in the connector. | Insert the selected email into shared history under those choices. Confirming one message authorizes only that publication. Future-thread synchronization requires its own enrollment. |

Selecting an existing target leaves its business fields intact. When the owner verifies the source and destination are already associated, return the existing target ID. A conflicting or archived target needs a decision before any insert. Remove the inline **Setup guide** from both the configuration and setup-required views. Keep actionable consent, missing-configuration and disconnect feedback next to the relevant controls.

## One private review lifecycle

Extend the existing `ReviewRecord` with a versioned, typed source reference. A People contact carries its provider contact key, a correspondent its account-scoped correspondent key, a Calendar event its calendar and event keys, and a selected message its mailbox message key and fingerprint. An enrolled mail classification also carries its Inbox or Sent stream and classification. Manual imports use their own source bindings and work without a classifier or mail enrollment. Read existing mail rows as their original source variant and preserve their identifiers, versions and pending answers. Reuse the connector work store and review UI. [Review contract](../../src/mail_review.py) · [Encrypted work store](../../src/mail_work.py) · [Mail review operations](../../api/app/mail.py)

Create one pending review per independent event only when a business decision is open. Keep its candidates, dependencies, evidence, issues and version in GoogleConnector under the authorized actor, account, installation and Environment. Ask only the unresolved questions. Record each correction with its author and the review version. A complete manual selection can execute on the person’s explicit action. After a human resolves an issue, report **Created after review** when the owner confirms the insert, or **Already exists** when it verifies an existing result. Report technical failures separately so the user can tell which imports need a decision.

## Destination contract

The embedded site calls its connector API. The connector backend requests scoped matches and validates the proposed action through the owning ERP API. Preflight is read-only and returns permitted candidates, versions and specific issues. Send only the lookup fields it needs. Keep the Google email body and unapproved evidence private until publication. Once the decision is complete, send the typed insert command with the confirmed target, audience where applicable, source identity, fingerprint, and stable operation ID. The legacy CRM resolve and commit handlers currently consume ERP receipts, so moving their buttons would still leave ERP staging in the path. [CRM receipt resolution](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/crm/intake/connector.py) · [CRM email publication](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/crm/emails/service.py)

Before dispatch, GoogleConnector checks the current grant and reviewed source fingerprint. At commit, ERP verifies the authenticated connector, effective actor, installation and binding, current grant generation, destination permissions and target versions. The owner commits the business insert, source association and audit together where they share a transaction. A stale review version cannot claim execution twice. After a timeout, reconcile by the original operation ID before retrying. Replaying a confirmed insert returns the original result. Dismissal before dispatch produces zero ERP writes.

## Cutover and ERP cleanup

1. Introduce the compatible review format and destination operations first. Exercise them alongside the old path on the verified local SQLite DataSource. Preserve existing source associations so reselecting a previously imported item finds its target.
2. Switch each Google binding to the connector workflow with a single writer. Stop accepting new legacy selections for that binding, including from stale tabs. Allow already-issued receipts to finish within their ten-minute lifetime, then direct users with expired selections to reselect in GoogleConnector. Never reconstruct publication consent from an old receipt. During rollback, reconcile in-flight operations before another writer takes over.
3. After the last Google receipt drains, remove the Google submission buttons and messages, CRM review components and Google-only receipt handlers. Retire the **Submitted records** route and navigation after checking its remaining consumers. Replace the old Google guidance and browser fixtures in both repositories. Document the new ownership in the ERP connector contract and connector authoring guide. Published CRM history, CRM editing, and the generic receipt infrastructure still used by Finance have separate consumers. [ERP receipt listing](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/user_preferences/evidence.py) · [ERP route consumers](https://github.com/MainSequenceCorp/Main-Sequence-ERP/blob/main/src/app/App.tsx)

## Acceptance criteria

- Complete all four manual flows inside the embedded connector. Verify the resulting ERP ID or association and check that none of the flows posts to the legacy evidence endpoint or opens **Submitted records**.
- Open an ambiguous Contact, reload, then resolve or dismiss it. Verify one private review, zero ERP writes while pending, and one result after two concurrent submissions. Resume a pending Inbox or Sent review written in the old format.
- Confirm a specific email and audience. Verify the ERP receives no body before confirmation. Reject changed content, another actor’s review, and a commit after disconnect or installation deactivation.
- Replay a lost insert response and reselect a previously imported Calendar event after a provider edit. Verify a single insert and preserved ERP business fields. Exercise outstanding receipts, expired selections, and the independent Finance consumer through cutover.

## Local verification

The connector suite covers legacy Inbox and Sent reviews, concurrent confirmation, changed message content, isolation between accounts and recovery from a lost insert response. The local HTTP suite exercises GoogleConnector, ERP and CRM against isolated MetaTables SQLite with a controlled Google provider. The cutover tests cover outstanding and expired Google receipts and the Finance banking workflow. Desktop and touch browser checks exercise the connector form and the ERP configuration dialog. Hosted rollout requires separate approval. [Connector recovery tests](../../tests/test_manual_import.py) · [Connector browser test](../../tests/manual-review.browser.mjs) · [Local HTTP suite](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/tests/erp/crm/integration/test_google_contacts_connector_live_local.py)
