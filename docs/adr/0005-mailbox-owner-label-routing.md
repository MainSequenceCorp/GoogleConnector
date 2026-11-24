# ADR 0005 · Let mailbox owners use Gmail labels to route email to ERP concepts

**Status** Implemented locally · **Date** 24 November 2026

## Decision

Give each mailbox owner a **Label rules** editor in Google Workspace configuration. The owner selects an existing Gmail label, chooses Inbox or Sent, and decides how the connector uses that label. The default is an empty rule set. Every eligible message still enters the import, including messages with no labels mapped by the owner.

| Owner’s choice | Example for Inbox | Effect |
| --- | --- | --- |
| **Suggest concepts** (default) | `Alba` → Vendor bill and Supplier quotation | The LLM sees the subject and the two suggested concept keys. It can choose either, another allowed concept, multiple concepts, or skip. |
| **Route directly** | `Supplier invoices` → Vendor bill | A matching message goes straight to the vendor-bill extractor. This saves the subject-classification call and authorizes opening the selected message under the existing enrollment. |
| No matching rule | An unfamiliar supplier sends “Invoice 4817” | The existing subject classifier decides whether to open it. |

Store one rule set **per owner, connected Google account and stream**. One Inbox rule can suggest concepts across destinations the owner may use. Each destination retains its own enrollment, model consent, PDF permission and ERP authority. A Sent rule can target an outgoing Purchase order or Customer invoice where those operations are enabled. An Inbox Vendor bill rule applies only to Inbox. The administrator continues to select the installation’s model and the workflow sets its daily UTC time. [Existing ERP classes and direction](0002-email-to-erp-concepts.md#implemented-workflows) · [Job and model configuration](0004-scheduled-email-object-extraction.md)

Gmail supplies the labels. For example, an owner can configure an incoming Gmail filter for a supplier’s dedicated billing address to apply `Supplier invoices`. The connector reads the labels on each individual message. The existing `gmail.readonly` grant permits label discovery. Creating filters, applying labels and archiving messages remain actions in Gmail. An Inbox filter that also archives its matches removes them from the existing Inbox enrollment. [Gmail filter behavior](https://developers.google.com/workspace/gmail/api/guides/filter_settings) · [Gmail label listing and scopes](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.labels/list) · [Connector stream eligibility](../../src/mail_reader.py)

## Owner experience

In **Settings → Connectors → Google Workspace → Configure**, show **Label rules** below **Account**. Open the editor when Gmail access and an authorized mail-import destination are available. Otherwise, explain whether the owner needs to connect Google, grant Gmail access or ask their ERP administrator for an email import workflow. Fetch label options only when the owner opens the editor. Use one editor across destinations so the owner can see conflicting rules together. Select **Inbox** or **Sent** at the top. Show the connected account and a table with **Gmail label**, **Action** and **ERP concepts**. An empty table explains “Messages are classified from their subjects. Add a rule to use a Gmail label.”

1. **Add rule** opens a searchable picker of this mailbox’s user-created labels. Display the Gmail name and submit its immutable ID. Exclude system labels such as `INBOX`, `SENT` and `IMPORTANT`. A rename updates the display. A deleted label shows **Label unavailable** and can be replaced or removed. A new label with the same name has its own ID. [Gmail label identity](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.labels)
2. **Suggest concepts** opens a multi-select ERP concept picker. **Route directly** requires one concept and shows “Matching messages can be opened for this concept even when the subject is vague.” Use business names with a destination subtitle, such as **Supplier quotation · Purchasing**. Make the stream boundary visible with “Archived messages are outside Inbox imports.”
3. **Save rules** commits the edits for the displayed stream together. Owners can edit or remove individual rows or save an empty list to restore subject-only classification. Cancel discards local edits. Preserve drafts on save errors. On a revision conflict, offer to reload the current rules before the owner reapplies their changes. Switching account or stream must never submit a draft to the new scope.

Use the connector’s `FormField` and searchable SDK resource picker. Keep selected names visible across searches, support keyboard and touch, and distinguish an empty list from an unavailable Gmail connection. Opening the editor, searching, and saving rules require zero email-body or model calls. [Connector configuration](../../web/Configuration.tsx) · [Form field](../../web/FormField.tsx) · [Existing model picker](../../web/MailJobSettings.tsx)

## Backend contract

**Persistence.** The connector stores the rules in the existing encrypted `MailWork.private_data`, with one configuration row per scope. Derive its UID from the installation, Environment, authenticated actor, existing Google account key and stream, using a namespace specific to label rules. Use `status="label_rules"`, `parent_uid=uid`, and `scheduled_at=NULL`. A missing row reads as an empty set. Each rule contains `label_id`, `mode` (`suggest` or `direct`) and distinct `class_keys`. The keys are the existing ERP registry identifiers. This design uses the current MetaTable and its version guard. [Scoped encrypted storage](../../src/mail_work.py) · [Current MetaTable](../../src/oauth_models.py)

**Owner API.** All paths below are relative to `/api/connector/v1/mail-import/`. Require an explicit `stream=inbox|sent`. Resolve the actor and account from verified request identity and the owner’s current Gmail grant. Check destination admission on the server. The scheduler workload has its separate execution endpoint. [Existing owner routes](../../api/app/mail.py) · [Owner identity boundary](../../api/app/main.py)

| Request | Contract |
| --- | --- |
| `GET label-rules/options/?stream=inbox` | Return `labels[{id, display_name}]` from Gmail `users.labels.list` and `concepts[{class_key, display_name, destination}]` from the owner’s admitted executable bindings for this stream. Request only label ID, name and type from Gmail. Return the connection UID, generation and rule revision so the editor can verify its account. Fetch on editor open or refresh. |
| `GET label-rules/?stream=inbox` | Return `{revision, rules}` for this account and stream. The opaque revision identifies the scope, current grant generation and stored row version, including the initial empty set. |
| `PUT label-rules/?stream=inbox` | Accept the full replacement `{expected_revision, rules}`. Recheck the grant, validate changed rules, then compare and write atomically. Return the saved representation. A stale revision, including a save after an account switch, yields `409`. Missing authority yields `403`. Invalid mappings yield a field-specific `422`. |

For example, saving Inbox rules would send the following request body. Gmail supplies the label IDs and the preceding GET supplies the actual revision.

```json
{
  "expected_revision": "<revision from GET>",
  "rules": [
    {"label_id": "Label_12", "mode": "suggest", "class_keys": ["finance.vendor_bill", "purchasing.supplier_quotation"]},
    {"label_id": "Label_18", "mode": "direct", "class_keys": ["finance.vendor_bill"]}
  ]
}
```

Allow one rule per label in each stream. Require one or more distinct concepts for a suggestion and exactly one for a direct route. Validate newly selected labels against the current mailbox and targets against the current stream’s executable registry and permissions. The existing concepts endpoint also exposes catalogue-only entries, so its full result is too broad for this picker. Previously saved unavailable targets can remain dormant or be removed. A failed Gmail lookup leaves the saved revision intact. Retain the versioned row on clear so a stale writer cannot resurrect deleted rules. [Current catalogue endpoint](../../api/app/mail.py) · [Executable workflows](0002-email-to-erp-concepts.md#implemented-workflows)

## Runtime decision

The daily Job and **Check now** use the same resolver. The Gmail reader already receives message-level `labelIds` with subject metadata. Carry the matched IDs into local routing. This adds no Gmail request to discover labels on each scanned message. Keep the current exclusions for drafts, spam, trash, blank subjects and suppressed security-code subjects ahead of any shortcut. [Metadata reader](../../src/mail_reader.py) · [Shared import worker](../../src/mail_import.py)

```mermaid
flowchart TD
    owner["Owner saves label rules for one account and stream"] --> rules["Read current rule set"]
    scan["Daily Job or Check now"] --> meta["Read eligible message subject and label IDs"]
    rules --> match{"Which authorized mappings match?"}
    meta --> match
    match -->|None| subject["LLM classifies subject"]
    match -->|Hints or conflicting targets| hinted["LLM classifies subject with suggested ERP keys"]
    match -->|One agreed direct target| selected["Select ERP concept"]
    subject --> decision{"Inspect a concept?"}
    hinted --> decision
    decision -->|No| skip["Skip body"]
    decision -->|Yes| selected
    selected --> extract["Recheck access and routing, then read selected content and run typed extraction"]
    extract --> erp["Use existing ERP evidence, match-or-create and review rules"]
```

Intersect each matched rule with the concepts eligible for **this invocation**. That includes stream, current ERP admission, enrollment, accepted model and, for automatic reads, the destination’s daily opt-in. An entirely inactive mapping contributes nothing. Apply the following precedence to the remaining matches.

| Effective matches on one message | Routing decision |
| --- | --- |
| No targets | Use the existing subject-only call. |
| Suggestions only | Pass the union as hints alongside the full allowed class set. |
| One distinct direct target, with all other matches absent or agreeing | Bypass subject classification for this message. Dispatch only to that target’s authorized destination. Two labels pointing to the same bill class still produce one extraction. |
| Different direct targets, or a suggestion for a different target alongside a direct target | Ask the subject LLM once with the union of matched keys as hints. An ambiguous label combination alone never opens a review. |

Add optional `suggested_classes` to each subject item in the DSPy classification signature so hints stay attached to the correct message in a batch. Send only the temporary message index, subject and eligible ERP keys. Gmail label names, raw IDs and unrelated labels stay inside the connector. Each destination receives only its selected classes for body extraction. A vague, nonempty subject such as “Your document is ready” can take a direct route. An ordinary payment reminder bearing an invoice label can still be skipped by the extractor. [Subject classifier and extraction signatures](../../src/mail_inference.py)

**What counts as classified.** The label selects a candidate type. The body and permitted attachments supply field evidence. With a complete new supplier and bill, the ERP can create both automatically. With only the due date missing, save one review containing both candidates, ask for that date, and write neither business object until resolved. A label conflict, label name or direct route provides no evidence for a supplier identity, amount or due date. [Existing terminal outcomes](0002-email-to-erp-concepts.md#terminal-outcomes) · [Invoice example](0002-email-to-erp-concepts.md#supplier-invoice-with-a-missing-due-date)

## Edits, retries and verification

Include the routing-contract version, rule-set revision and a fingerprint of the message’s **effective** matches in the existing subject cache key. Keep its mailbox, stream, grant, model, subject and allowed-class boundaries. Save the routing revision, mode and matched class keys with pending selected work. For a label-dependent route, recheck current rules, matching label IDs and enrollment before requesting the body. If the mapping changed, reroute that pending message from metadata. Check the full response’s labels before sending passages to the LLM in case Gmail changed during the read. A configuration or metadata failure leaves the pending read retryable. Completed messages, existing reviews and the mailbox checkpoint retain their identities when rules change. Edits apply prospectively and do not initiate a historical import. [Decision cache and recoverable work](../../src/mail_import.py)

The connector regression suite exercises the API, routing and retries on local SQLite. The browser checks exercise owner settings at desktop and touch widths. [Backend tests](../../tests/test_mail_labels.py) · [Browser checks](../../tests/label-rules.browser.mjs)

Verification covers the following cases.

- Start with an existing enrollment and zero rules. An unlabeled invoice follows the current classifier, an unrelated subject stays unopened, and Inbox rules have no effect on Sent or another owner’s mailbox.
- Exercise all four precedence cases in a mixed batch. Count subject calls and body reads. A direct-only batch makes zero subject calls. A conflict uses subject classification and cannot by itself create an ERP review.
- In the actual desktop and touch configuration screens, add, edit, search, save, reload and remove rules. Verify human-readable names, a renamed label’s stable ID, and a deleted/recreated label remaining unbound. Two tabs saving the same revision must produce one successful update and one conflict.
- Repeat through the Job and **Check now**. Cover revoked access, model changes, a destination switched to manual, labels removed before reading the body, and replay after a rule edit. Assert no duplicate ERP writes and no body read from an excluded stream. Verify the complete-invoice and missing-due-date outcomes on the local ERP SQLite runtime.
