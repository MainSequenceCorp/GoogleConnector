# ADR 0002 · Classify Inbox and Sent mail separately by subject, body and ERP concept

**Status** Implemented locally for the workflows below · 23 November 2026

**Scope** Import of business records from Gmail across ERP modules. Inbox and Sent have separate enrollment, classification rules and permitted actions.

## Decision

GoogleConnector first determines where the individual message came from. **Inbox** answers “What did someone send or ask us?” **Sent** answers “What did our team send or ask someone else?” Each stream runs subject → selected body or document → ERP concept, with its own allowed classifications and expected ERP record types. The mailbox owner can enable Inbox alone. Ordinary mail needs no user-created label or known-sender list.

**The LLM classifies and extracts. GoogleConnector selects the expected ERP record. DSPy declares the input and output types for the call.** The connector and the receiving ERP module use the same versioned Pydantic intake type. This applies to supplier quotations in Purchasing, bills in Finance and every classification in the registry. Missing document facts are optional during extraction. A subject classification selects an extraction type. Only a confirmed unattended insert of the intended business record by its owning ERP module earns the outcome **Automatically classified**.

**Every ERP object in a DSPy result follows the same match-or-create rule, at every depth.** For the primary object, each nested business object and each list element that represents one, the connector uses the owner’s minimum facts to resolve a unique existing record or plan its creation. A new dependency can be created automatically. Needing several creates does not itself trigger review. One unresolved required decision holds the whole event before its first write.

### Implemented workflows

The shared version 1 catalogue defines 111 subject classes across 14 ERP families. Each class has stream permissions and a concrete Pydantic output type for DSPy. Four classes currently have an authorized ERP operation. The connector exposes the stream-specific catalogue at `GET /api/connector/v1/mail-import/concepts/`. Supplying `stream` and `classification` returns the exact extraction schema without opening a message. Registering another class for automatic delivery requires its owner to implement and verify the operation. [Shared catalogue](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/erp_mail_contracts/catalogue.py) · [Typed projections](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/erp_mail_contracts/registry.py) · [Executable bindings](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/erp_mail_contracts/commands.py)

| Enabled destination | Inbox | Sent | Confirmed ERP result |
| --- | --- | --- | --- |
| Finance | `finance.vendor_bill` | `finance.customer_invoice` | An incoming bill can create its supplier and a draft invoice. A cited PO uses Purchasing's receipt guards. An outgoing invoice reconciles to a posted customer invoice with matching issuer, customer and observed terms. |
| Purchasing | `purchasing.supplier_quotation` | `purchasing.purchase_order` | A draft Purchasing order, with its supplier, itemized lines and Catalog references. The plan resolves each item's unit, unit group and category and reuses a repeated item across lines. |

An administrator registers and enables the desired workflow bindings on the Google Workspace installation. The administrator selects a saved provider, model and thinking-level profile in the email extraction Job settings. The operator configures the provider credentials on the connector. In the Google Workspace configuration, the mailbox owner grants Gmail access, selects a destination and stream, sets a start date and enables it. PDF text is opt-in. The platform Job checks enrolled streams with automatic extraction on at the daily UTC time configured in the Job workflow. [Scheduling decision](0004-scheduled-email-object-extraction.md) **Check Inbox now** and **Check Sent now** use the same worker. A scan uses only Gmail metadata for subject routing. Enrollments sharing a mailbox, stream, processor and permitted class set can reuse a routing decision. [Connector worker](../../src/mail_import.py) · [DSPy signatures](../../src/mail_inference.py) · [Configuration and review](../../web/MailImport.tsx)

The API first submits the typed event to the owning module with `execute=false`. A ready event goes straight to `execute=true` after a fresh authorization check. Owners build the whole plan again and commit it with the module-policy and reference guards. A pending event is stored in the encrypted connector table at migration `0004`. Its `ReviewRecord` keeps one typed candidate, field-level source citations and spans, per-object decisions, dependency links, and the outstanding questions. The exposed record version fences competing resolutions. Completing its last issue immediately reruns preflight and execution. The activity list reports the confirmed ERP record ID. [ReviewRecord](../../src/mail_review.py) · [Storage and concurrency](../../src/mail_work.py) · [Import API](../../api/app/mail.py)

### Expected workflow

1. **Read emails from the enrolled Inbox or Sent stream.** Discover eligible individual messages and read their subjects. Keep each provider message ID in the connector. Fetch the body only for a message selected by the next step.
2. **The LLM classifies each email from its subject.** GoogleConnector sends temporary IDs, subjects and the allowed classes for one stream. The LLM returns `skip`, `uncertain`, or `inspect` with one or more **specific catalogue keys**, such as `purchasing.supplier_quotation`. A family such as “Purchasing” is too broad to select an output model. An inconclusive subject stays unopened.
3. **GoogleConnector sends the subject and body to the LLM with the mapped output type.** For each admitted class, the connector looks up the expected Pydantic record by stream, classification and contract version. It binds that record to a DSPy output field, reads the selected body, and supplies the subject and normalized body to the LLM. Include attachment passages only if admitted. The LLM extracts the evidenced facts. The DSPy adapter parses its response against the declared type. The connector checks the class and evidence against the bound schema. For a supported import, recursively visit the returned object, every nested field and every list element. Assemble the match-or-create decisions for the whole event before the first write. Execute ready creates in dependency order and pass each confirmed ID to every field that references it.

### Match or create at every depth

The owner publishes two different minimums for each registered ERP object type. **Minimum to match** means a supported set of identifying facts, the permitted lookup scope and the evidence needed to verify one compatible existing record. **Minimum to create** means the business facts, role, and required references for the owner’s create command, including its semantic checks. A reference can be supplied by a verified match or by a fully specified prerequisite create. Trusted context supplies actor, company defaults where the owner allows them, request IDs and version checks. Omission is valid in the DSPy extraction schema. It never supplies a missing business fact. Matching an existing record can require fewer facts than creating it.

| At each object, before writing | Object decision |
| --- | --- |
| One compatible, active record is verified by the owner’s match rule | **Match** (`use_existing`). Retain its verified UID and bind it wherever this object is referenced. Missing create-only fields do not block this match. |
| The duplicate check establishes no match and the creation minimum is met | **Create** (`create`). Keep the typed object, citations and dependencies. It can execute unattended when the intended operation is supported and authorized. This applies equally to an object nested several levels down. |
| An actionable object is ambiguous, conflicting, or lacks facts needed for either decision | Gather the other objects’ decisions too. Save **one Needs review** with the exact object, indexed field path, candidate matches and missing fact or decision. The reviewer resolves it to match or create, or dismisses the event. |
| A service, contract or grant failure prevents checking | End as **Processing failed**. An unavailable lookup cannot establish that a new record is needed. |

Visit optional objects when supplied. An entirely absent optional object creates no task. Inside an owner-managed aggregate, evaluate each row and validate its business-object references recursively. For a new Purchasing order, each line is a create inside the order command, and each line’s Catalog item gets its own match-or-create decision. For an existing order, verify its lines against that order. A conflicting quantity on an otherwise matching document raises a review issue on the affected line. If the same item appears twice, resolve it once and bind its UID to both lines while retaining both source paths. An embedded value such as an amount, an identity detail or an evidence span stays on its owning object. A reference-only notice can match its named target. Creating that target requires evidence of a supported creation event under the stream’s binding.

**Review is driven by open issues.** When every required value is present and every required match-or-create decision is resolved, execute the authorized operations immediately. Create zero review records. If a person is needed, open one review and ask only the outstanding questions. Ready objects appear as context and require no confirmation. If the primary business record is newly inserted without human intervention, finish as **Automatically classified**, even when several dependencies were also created. If the primary event is already fully represented, verify it and finish as **Already exists** before writing unneeded dependencies. A new prerequisite alone never completes the event.

### Terminal outcomes

Use one initial outcome per business event in the email. A bill and the new party it requires are one event with two object results. An email containing two independent events can have two different results. Show each beside its event. A replay of a completed delivery returns its original result. If a person later completes an item that needed review, the original import still counts as **Needs review**.

| Outcome | When the import finishes here |
| --- | --- |
| **Automatically classified** | The owning ERP module inserted the intended business record without human intervention and its ID is confirmed. A Finance vendor bill saved in draft qualifies. |
| **Needs review** | GoogleConnector saved a pending `ReviewRecord` with the related candidate objects, their dependencies, evidence and the questions a person must resolve. At this point there are zero ERP business writes for that event. A failed review save ends as **Processing failed**. |
| **Already exists** | The owner verified the same business record already exists. For example, a second email contains the same supplier bill, or Sent contains our already-issued customer invoice. Conflicting amounts under the same reference require review. |
| **Skipped** | There is no applicable import. Examples include out-of-scope mail, a subject too vague to open automatically, ordinary correspondence and a document outside the supported workflows. |
| **Processing failed** | Access, configuration or a service error prevented completion. If an ERP write timed out, check its original request ID and record contents before any retry. If the commit cannot be established, report that uncertainty. |

### Workflow diagram

```mermaid
flowchart TD
    subgraph run["Email import"]
        read["1. Read enrolled Inbox or Sent subjects"] --> subject{"2. LLM classifies the subject"}
        subject -->|Candidate class| bind["Connector binds the registered DSPy output type"]
        bind --> extract["3. LLM extracts from the selected subject and body"]
        extract --> valid{"Validate class and evidence"}
        valid -->|Supported ERP event| visit["Visit each ERP object, including nested list items"]
        visit --> decide{"Apply this type's match and create minimums"}
        decide -->|One verified match| match["Bind the existing ERP record"]
        decide -->|No match and enough to create| create["Plan the owner's create operation"]
        decide -->|Missing or conflicting evidence| issue["Collect the object and exact blocker"]
        match --> more{"More objects to check?"}
        create --> more
        issue --> more
        more -->|Yes| visit
        more -->|No| event{"Can the whole event proceed?"}
        event -->|Zero open issues and all actions authorized| write["Execute in dependency order and confirm the primary insert"]
        event -->|One or more open business issues| hold["Save one ReviewRecord with objects and blockers"]
        valid -->|Actionable source needs clarification| hold
    end
    read -->|Outside enrolled scope| skipped["Skipped"]
    subject -->|Skip or too vague to open| skipped
    valid -->|No applicable import| skipped
    hold -->|Saved before writes| review["Needs review"]
    event -->|Primary event already fully represented| existing["Already exists"]
    write -->|Confirmed unattended insert| inserted["Automatically classified"]
    review -->|Reviewer supplies the last missing fact| visit
    review -->|Reviewer dismisses event| dismissed["Dismissed"]
    write -->|Confirmed insert after resolution| reviewed["Created after review"]
    run -.->|Access, configuration or service prevents completion| failed["Processing failed"]
```

If the body contradicts the subject, the connector can bind one other enabled class in the same destination and stream and repeat extraction using the same passages. A second mismatch or an unreadable actionable document yields a source question. A vague subject stays unopened. For multiple candidate events, bind only the selected return types and respect each destination’s audience.

### What happens when an event needs review

**Decision.** Add a durable, private `ReviewRecord` in GoogleConnector, one per independent event that needs a person. The connector saves it before calling any ERP write endpoint. Authorized, read-only ERP lookups can identify possible matches. The connector can validate a candidate locally against the pinned owner schema. The owner still enforces its business rules when it executes a command. An event can run unattended when every required operation is authorized and every identity and required value is established. A new identity needs its own creation authority. Permission to import a Finance bill alone cannot authorize creating a Base party. Unrelated mail, vague unopened subjects and technical failures do not create review items.

GoogleConnector owns private MetaTables for Google connections, OAuth attempts, clients and mail import work. The mailbox “Review email” action for CRM retains its existing evidence-receipt workflow. Automated import exceptions use the encrypted mail work table and owner-scoped review API. [Connector models](../../src/oauth_models.py) · [Current mailbox review](../../web/Mailbox.tsx) · [ERP evidence receipts](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/user_preferences/evidence.py)

| What the review record stores | What the reviewer sees or can do |
| --- | --- |
| **Source and access** | Environment, installation, enrolled mailbox and actor, stream, message ID and stable event key. Show the subject and only the evidence this person has permission to see. Restrict access to the enrolled source and authorized destination audience. When the destination is ambiguous, keep the item private to the authorized mailbox reviewer. |
| **Candidate ERP objects** | Show the primary record and each dependency with its typed fields and decision. On a new supplier’s bill, the supplier can be ready to create while the bill is pending. An ambiguous identity exposes the verified alternatives for that question. The invoice lines belong to Finance’s invoice command. |
| **Evidence** | Beside each extracted value, show the relevant email quotation or attachment excerpt, its message or part reference, page or text span and the source fingerprint. Preserve the original extraction. Record a reviewer’s correction separately with its author and basis. Retain only approved excerpts for the permitted retention period. |
| **Reason for review** | Identify the precise field or decision blocking the import. For an ambiguous identity, show the authorized ERP matches and their distinguishing facts. An absent field matters only if it blocks the intended action. A missing due date blocks a standalone Finance bill. An omitted optional note does not. |
| **Decision and result** | Record the review version and which issue the reviewer resolved. Track the event execution state and confirmed primary ERP ID. Report completion of the bill only after Finance confirms the invoice UID. |

| Reviewer decision | Result |
| --- | --- |
| **Resolve a pending issue** | Supply the missing fact or select a verified match and submit that resolution. Recompute the issues for the whole event. Keep the review pending only if at least one issue remains. |
| **Last issue resolved** | Recheck the grant, owner permissions, duplicate matches and required fields. When validation passes, claim the current version and run the ready operations in dependency order. Submitting the last resolution is sufficient. |
| **Confirm an existing record** | Verify the same event or document against the selected ERP ID. Close as **Already exists** and retain that ID. Selecting a supplier as the party on a bill only resolves the party field. |
| **Close without creating** | The reviewer can dismiss a pending event. Dismissal closes the review, discards the retained source and leaves the ERP untouched. |

A repeated delivery returns the existing result. Submitting the last resolution atomically updates the review version and claims execution so a second submission cannot start another create. Re-evaluate changed evidence before dispatch and ask again only if it opens a specific business issue. Preserve the original automated outcome **Needs review**. A confirmed insert using a human-supplied resolution finishes as **Created after review**.

#### Implemented ReviewRecord model

GoogleConnector encrypts the review payload in its mail work table. The row binds the actor, Environment, installation and enrollment. The API exposes the following Pydantic fields. `CatalogueEvent` is a union of all 111 registered types, discriminated by the exact classification key. The review endpoint checks that the class belongs to this enrollment. A Finance bill therefore loads as a `BillAssertion` with a typed invoice, lines and supplier. Purchase orders and other enabled classes load as their own registered types. [ReviewRecord and validation](../../src/mail_review.py) · [Encrypted work storage](../../src/mail_work.py)

```python
class ReviewRecord(Strict):
    uid: UUID
    version: int = Field(gt=0)
    contract_version: Literal["1"] = VERSION
    status: Literal["needs_review"]
    binding: str
    stream: Literal["inbox", "sent"]
    classification: str
    message_id: str
    subject: str
    candidate: CatalogueEvent | None = None
    spans: list[SourceSpan] = Field(default_factory=list)
    objects: dict[str, ObjectDecision] = Field(default_factory=dict)
    issues: list[Issue] = Field(min_length=1)
    answers: dict[str, str] = Field(default_factory=dict)
```

Each `ObjectDecision.candidate_path` identifies the relevant part of the typed assertion. `depends_on` names prerequisite objects in the same record. Each populated source value has a citation containing its JSON Pointer, source part and exact quote. The corresponding span stores its start, exclusive end and SHA-256 fingerprint of the normalized part. A missing field produces a question when the owner needs it for the intended action. A reviewer-supplied answer is recorded separately from the email evidence. Replacing source text triggers a fresh extraction and clears corrections tied to the previous candidate.

#### Supplier invoice with a missing due date

Assume North AG is a registered operating company using EUR. Directory has verified that Alba GmbH is new and that the actor can create it. The body identifies the supplier, invoice number, service, amounts and invoice date. The sole missing requirement is the due date. This example constructs the actual API record and serializes it with the same code used by the importer.

```python
from uuid import UUID

from erp_mail_contracts import BillAssertion, verify_evidence
from src.mail_review import ReviewRecord, source_spans

parts = {
    "body": "Alba GmbH bills North AG. Invoice S-4711 dated 2026-11-20. "
            "Pump service: 2 at EUR 120.00 each. Total EUR 240.00."
}
quotes = {
    "/classification": "Alba GmbH bills North AG",
    "/source_facts/supplier/name": "Alba GmbH",
    "/source_facts/supplier/kind": "GmbH",
    "/source_facts/buyer_name": "North AG",
    "/source_facts/currency_code": "EUR",
    "/source_facts/invoice_number": "S-4711",
    "/source_facts/printed_total": "Total EUR 240.00",
    "/record/document_date": "2026-11-20",
    "/record/lines/0/description": "Pump service",
    "/record/lines/0/quantity": "2 at EUR",
    "/record/lines/0/unit_price": "120.00 each",
}
bill = BillAssertion(
    classification="finance.vendor_bill",
    record={"document_date": "2026-11-20", "lines": [
        {"description": "Pump service", "quantity": "2", "unit_price": "120.00"}
    ]},
    source_facts={
        "supplier": {"kind": "organization", "name": "Alba GmbH"},
        "buyer_name": "North AG", "currency_code": "EUR",
        "invoice_number": "S-4711", "printed_total": "240.00",
    },
    evidence=[{"part": "body", "path": path, "quote": quote} for path, quote in quotes.items()],
)
verify_evidence(bill, parts)
review = ReviewRecord(
    uid=UUID("00000000-0000-4000-8000-000000004711"), version=3,
    status="needs_review", binding="google-workspace.finance.mail-import",
    stream="inbox", classification=bill.classification,
    message_id="msg-4711", subject="Invoice S-4711",
    candidate=bill, spans=source_spans(bill, parts),
    objects={
        "supplier": {"label": "Alba GmbH", "candidate_path": "/source_facts/supplier", "action": "create"},
        "bill": {"label": "S-4711", "candidate_path": "/record", "depends_on": ["supplier"]},
    },
    issues=[{"path": "bill.due_date", "question": "What is the due date?"}],
)
stored = review.model_dump(mode="json", exclude_none=True)
assert ReviewRecord.model_validate(stored) == review
```

| Directory decision | Bill information | Result |
| --- | --- | --- |
| Alba is new and ready to create | Complete | Create one party and a draft bill referencing its UID. Report **Automatically classified**. |
| Alba is new and ready to create | Due date missing | Hold both writes. Display Alba as ready and ask only for the bill’s due date. |
| Two plausible issuers | Complete | Ask which verified party issued the bill. |
| Two plausible issuers | Due date missing | Show the identity and date questions in one review. Submitting either answer leaves only the other pending. |

Submitting `{"version": 3, "answers": {"bill.due_date": "2026-12-20"}}` to the review resolution endpoint triggers another authorization and duplicate check. Finance then commits the new supplier and the draft bill together. The outcome is **Created after review** and includes the confirmed invoice UID.

#### Creating the supplier and its bill

In the existing ERP, a supplier on an independent bill is an active Business Directory `Party`. For this provider the Directory input is `PartyInput(kind="organization", name="Alba GmbH")`. A provider can also be a person. Finance reads the Base party at `InvoiceCreate.party_uid`. The invoice’s `kind="vendor"` establishes its direction. Purchasing also resolves supplier references from Base parties. [Base party schema](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/base/schemas.py) · [Finance reference checks](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/finance/service.py) · [Finance active references](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/finance/dependencies.py) · [Purchasing supplier lookup](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/purchasing/dependencies.py)

| Lookup result | Decision for this bill |
| --- | --- |
| A unique active party is verified | Mark `supplier` for reuse. Show the matched Base UID. An unattended match permits automatic import of a complete, authorized bill. A human-selected match keeps the import in the reviewed workflow. |
| Authoritative lookup confirms a new issuer | When the party’s required attributes are complete, schedule its creation automatically. Ask a supplier question only if the lookup actually leaves the identity unresolved. |
| Several candidates, an archived party or contradictory identifiers | Show the matches and conflict. Require identity resolution before either write. A search returning no rows for one spelling of the name is insufficient to establish a new identity. |
| The same bill already exists | Verify the invoice and stop before creating an unnecessary party. |
| The invoice refers to a purchase order | Compare the issuer with the supplier already on the PO. A match uses Purchasing’s receipt-guarded bill command. A conflict needs review before any creation. |

**Before the first write**, recheck current alternatives, duplicate bill, grants, `base.write` for a new party, `finance.write` for the bill, and the complete corrected bill data. The future `party_uid` can be validated as a resolved dependency at this point. Its value comes only from Base. A reviewer without party-create permission can select a verified existing supplier under their read access, or leave the whole event pending for an authorized decision.

1. The owner resolves the supplier and operating company, checks for existing bills, validates the lines and reconciles any printed total. If the supplier is new, Directory prepares its create statements and a stable party UID. A missing due date returns the one open question before either business write.
2. On a ready standalone bill, Finance binds the planned or matched party UID into its invoice command. It submits the guarded Directory and Finance statements in one governed transaction. A PO-backed bill commits the Purchasing order link and Finance bill together under the receipt guards.
3. The connector records the confirmed primary UID. A timed-out acknowledgement is recovered with the same event ID and verification of the stored terms. A second email for the same document can finish as **Already exists**.

```mermaid
flowchart TD
    candidate["Supplier Alba GmbH and bill S-4711"] --> prepare["Directory and Finance resolve identities and validate the bill"]
    prepare -->|Only due date missing| review["One connector review asks for the due date"]
    review -->|Date supplied| prepare
    prepare -->|Existing bill verified| existing["Already exists"]
    prepare -->|All required facts resolved| commit["One transaction creates the party if needed and the draft invoice"]
    commit -->|ERP UID confirmed| result["Automatically classified or Created after review"]
```

### Determine the stream before sending any subject to the model

Use Gmail’s built-in Inbox and Sent message membership from the enrolled account. Inspect each message independently, including inside a mixed conversation. Select new Inbox messages with `INBOX` and exclude messages with `SENT`. For a separately enrolled Sent stream select `SENT`. Exclude drafts, spam and trash in both. If a message appears in both views, handle it only through Sent when that stream is enabled. An Inbox-only enrollment skips it. Check these conditions from minimal provider metadata before passing any subject onward. Incoming mail automatically archived before discovery falls outside this Inbox definition. [Gmail system labels](https://developers.google.com/workspace/gmail/api/guides/labels) · [Message filtering](https://developers.google.com/workspace/gmail/api/guides/list-messages)

Membership identifies the source stream. Envelope addresses, recognized company aliases, recipients and the selected document establish who acted and in what role. The connector checks these as needed after subject triage. In a shared mailbox, identify the actual sender where available and preserve the difference between the sender and the authorized ERP actor. An internal forward, self-send or ambiguous company role cannot establish an external business event. Keep it as a reference, skip it, or send it for review.

| Business event | Inbox · what we receive | Sent · what we communicate |
| --- | --- | --- |
| Invoice | A supplier bills our operating company. Import a Finance vendor bill when the owner’s create checks pass. | We send our invoice to a customer. Verify the existing receivable. An ambiguous or missing match needs review. |
| Quotation | A customer asks us for a quote, or a supplier offers terms on our RFQ. | We quote a customer, or send an RFQ to a supplier. |
| Order | A customer places an order, or a supplier acknowledges our PO. | We acknowledge the customer’s order, or issue our PO to a supplier. |
| Payment reminder | A supplier chases a payable. | We chase a customer for a receivable. |

A receipt, an order and a request to pay can occur in one email. Represent distinct assertions separately. An invoice merely listing an order number produces one bill candidate with an order reference. A forwarded email’s quoted history supplies context only when explicitly selected. It does not generate fresh events on every reply.

## Existing boundaries

GoogleConnector already searches Gmail using a date window and metadata headers. Its current search projection includes sender and date. The importer's subject pass requests only the Subject header and the provider fields it needs to verify stream membership and the time window. Existing exact-message reads normalize plain text or HTML. The text parser can retrieve inline text but skips named attachments such as invoice PDFs. CRM’s selected-email submission carries the shared CRM readership as its audience. The automated mail importer uses its own DSPy programs, shared intake types, background worker and authorized ERP routes. [Gmail adapter](../../src/gmail.py) · [Review and submission](../../src/release_reads.py) · [Connector API](../../api/app/main.py) · [Google consent ownership](0001-connector-owned-oauth.md)

Today, `POST /api/connector/v1/mailbox/selections/` calls `submit_message` on the `crm.google-gmail` binding. It delivers evidence for resolution and commit. The receiver writes actor-scoped `IntakeReceipt` rows that expire after ten minutes. The result contains receipt references. The Gmail handler has no call to the Finance invoice create command. Automated imports use a separate destination binding and check authorization for the specific owner operation. [Gmail binding](../../src/capabilities.py) · [Selected-message handler](../../src/release_reads.py) · [ERP evidence receiver](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/user_preferences/evidence.py)

Finance already implements a standalone bill insert. `POST /api/finance/v1/invoices/` accepts `InvoiceCreate`. With `kind="vendor"`, the Finance service inserts a draft `Invoice`, its lines and an audit entry in one transaction, then reads back the invoice using the request UID. A purchase-order bill goes through `POST /api/purchasing/v1/orders/{uid}/bill/`. Purchasing commits the order’s `bill_uid` and the Finance bill in one transaction under its receipt checks. It returns the updated order. The importer can verify the Finance record using that `bill_uid`. [Finance endpoint](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/api/erp/finance/main.py) · [Finance insert](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/finance/service.py) · [Purchasing transaction](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/purchasing/service.py)

## How much mail is read

- **Enrollment.** Show the mailbox, selected stream, start date, enabled destinations, model processor, allowed body and attachment reads, and who can see the extracted data. Configure Inbox and Sent independently. An Inbox-only enrollment admits zero Sent subjects, bodies or attachments to classification. Every in-scope subject can reach the processor, including personal subjects. Historical import needs its own bounded selection. Sensitive domains such as People need an explicitly enabled audience. Disclose external inference and use a processor configured to exclude training on this data. [Google Workspace data policy](https://developers.google.com/workspace/workspace-api-user-data-developer-policy)
- **Subject pass.** Read the Subject header and keep the provider ID inside the connector. Suppress recognizable credentials and one-time codes locally before model dispatch. Bound subject length, batch size and tokens. Use compact definitions for the enabled classes in this stream. Return precise class keys or abstain. Validate that every temporary ID receives exactly one allowed answer. Treat blank subjects, “Re:”, “As discussed” and conflicting signals as uncertain. The default worker skips uncertain subjects before body retrieval. This makes the recall tradeoff visible without promoting every vague subject to a body read. [Gmail message retrieval](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users.messages/get)
- **Body pass.** Recheck stream eligibility, enrollment, grant, destination access and content budget before reading one message. Strip tracking markup, signatures, quoted history and irrelevant blocks locally. Cap characters/pages per item and per run. Build the second signature from the registry entry for each specific class selected at step 2. On a contradiction, return a typed mismatch and check the suggested class against the registry, or request review. A reply never authorizes opening the other side of the thread.
- **Attachment evidence.** “Please find attached” can justify inspecting the selected message’s attachment list. The current reader validates selected PDF parts and extracts text locally. Scanned pages that need OCR, oversized files and encrypted PDFs require readable source text from the reviewer. Pass only the relevant attachment passages alongside the selected subject and body, with page or part references. Multiple attachments can describe distinct business events. When an encrypted, oversized, missing or link-only attachment prevents a supported import, surface the missing evidence for review. Fetching links from mail would need a separate provider workflow.
- **Isolation and retention.** Subjects, bodies and attachment text are untrusted data. The inference call has a fixed response schema and no Gmail, network or ERP tools. Keep raw excerpts short-lived and out of ordinary logs and traces. Persist the minimum validated evidence under the destination audience and retention policy. Scope Finance and People correspondence to the authorized destination audience.
- **Background execution.** Checkpoint processed work per account and enrolled stream. Enabling Sent later establishes its own start time. Use a bounded time window and Gmail page token, deduplicate replayed messages and resume partial batches. Check the current installation, binding, stream enrollment and grant before content retrieval, model dispatch and evidence delivery. ERP rechecks authority before a business write. A disconnect or changed grant stops pending work under the old authorization. [Gmail synchronization](https://developers.google.com/workspace/gmail/api/guides/sync)

## DSPy and the ERP object contract

Every model invocation in steps 2 and 3 must use `dspy.Signature` and `dspy.Predict` with typed inputs and outputs. Publish each owner’s mail intake types in a versioned Python contract shared by GoogleConnector and the ERP receiver. The receiver validates the same schema version. Enabling an event class requires a registry entry with its stream, classification, expected type and destination. If the type or version is unavailable, the connector stops before body access.

The subject predictor receives only the stream, enabled class keys and a batch of temporary IDs and subjects. Its typed decisions carry an ID and one of `inspect`, `uncertain` or `skip`. The connector rejects missing IDs, extra IDs and classes outside the enrollment.

```python
from erp_mail_contracts.registry import binding_for
from src.mail_inference import extractor

key = "finance.vendor_bill"
assertion = binding_for("inbox", key).assertion_type()  # BillAssertion
predictor, envelope = extractor("inbox", key)
```

`extractor` binds a DSPy output named `result` to a Pydantic envelope whose `events` field accepts only the selected assertion type. The call receives the stream, its classification, the other enabled classes for this destination, and a dictionary of authorized passages. `matched` carries typed events, `ordinary` finishes this classification, `uncertain` raises a source question, and `mismatch` can rebind once. The connector validates the exact cited text against the passages before sending any candidate to the ERP. Its configured LM runs with the JSON adapter, prompt caching disabled and no DSPy history. [Production signatures and extraction](../../src/mail_inference.py) · [Connector runtime setup](../../src/runtime.py)

### Classification-to-model registry for email

The version 1 registry covers 111 subject classification keys. It maps each key to an extraction type. Enabling an automatic insert also requires a specific, implemented ERP create command for the intended business record, the owner’s authorization and a way to verify the resulting ID. Some classes only describe notices about existing records. The Inbox/Sent catalogue below defines which stream may use each key. Combine its direction rule with the matching registry row to get exactly one binding per eligible `(stream, classification)`. For example, Inbox → `purchasing.supplier_quotation` → `Extract[purchasing.OrderInput]`, while Sent → `sales.quotation_issued` → `Extract[sales.OrderInput]`. Both fit a subject such as “Quotation 850”, but they have different counterparties and owner models. If the subject alone cannot select a specific candidate, the default is `uncertain`.

- **`Extract[T]`** is the shared Pydantic projection of the linked canonical model `T`. The listed field paths are the allowlist. Use the original types, units, aliases and validation for provided values. Apply optionality recursively, including rows and nested models. Each extractable field accepts omission or null and defaults to unknown. Suppress business defaults during extraction. Exclude ERP IDs, write versions, actors, status transitions, and other owner-supplied facts from the model's authority. A reported status is evidence requiring independent verification.
- **`Notice[T]`** is an owner-typed reference to the indicated ERP concept for a communication that cannot establish a new record. Its optional fields are `document_reference: str`, `reported_state: str`, `requested_action: str`, `reason: str` and `effective_on: date`. A table model named as `T` identifies the target of a notice. Its storage columns are never exposed for generation. A notice carries the same evidence obligations as an extract.
- **Source facts** accompany both types. Use typed mentions for parties (role, name, stated external identifier), references (kind, value), dates (role, ISO value), amounts (role, decimal string, currency code) and items (source line, external SKU, description, decimal-string quantity and unit). These optional lists preserve unmatched people, vendors, PO numbers and line associations without inventing ERP UUIDs. Owners may specialize the source-facts schema, as Finance does for printed invoice values below. Bind evidence to populated fields with paths and passage spans. For nested values, apply the same allowlist and exclude internal references throughout.
- **Extraction signals.** The adapter accepts `matched`, `ordinary`, `uncertain` and `mismatch`. These respectively carry typed events, skip the message for this class, ask a source question, or select one other enabled class in this destination. A missing contract is a configuration failure.

The linked type names are existing ERP code. The shared contract package builds optional projections from those declarations and registers the notice and source-facts envelopes. The last column lists canonical fields for an extract or the evidence used to resolve a notice. `[]` denotes a nested list item. ERP and GoogleConnector must import the same specialized Pydantic type and version.

#### Required contract for every nested path

For **every** enabled `(stream, classification, version)`, the registry must describe every reachable nested field in the bound DSPy output, including each list element type. Declare whether a field is a value, a row owned by its parent command, or a separately identifiable ERP object. For each ERP object, pin the owner type, permitted sets of identifying facts and lookup, minimum creation facts and required links, permitted action in this stream, and the command or parent operation that can confirm the write. If a required nested binding is missing, report a configuration failure. Do not process only the parent.

When an ERP input uses a UID, DSPy returns the observed identifying facts in a typed child or source-facts entry. The connector maps those facts to the owner’s type and binds the confirmed UID into the command. The registry checks each concrete JSON Pointer against the owner’s schema, including the list index. Preserve source positions if several mentions resolve to one object. Rebuild links and revalidate them if a reviewed edit reorders the lines. The same resolution rules build the unattended execution plan and the `ReviewRecord` shown when an issue remains.

| Nested ERP object | Minimum and effect in the proposed import |
| --- | --- |
| Purchasing order → line → Catalog item → unit and category | For each line, an exact authorized Catalog item code can establish a match once the item is active and purchasable. For a new item, Catalog requires its name, code, kind, unit and category. Resolve the unit and category recursively. When complete and authorized, create the item and bind its UID to `/lines/0/item_uid` or the corresponding line. If, for example, its category cannot be established, hold the whole order with the issue on that item’s category. [Purchasing schema](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/purchasing/schemas.py) · [Purchasing checks](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/purchasing/service.py) · [Catalog schemas](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/catalog/schemas.py) · [Catalog item codes](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/catalog/metatables/__init__.py) |

#### Commercial records

| ERP family | Classification names | Expected DSPy record and canonical ERP source | Optional observed fields or identifying evidence |
| --- | --- | --- | --- |
| finance | `vendor_bill`, `customer_invoice` | [Extract\[InvoiceInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/finance/schemas.py) | `document_date`, `due_date`, `lines[].description`, `lines[].quantity`, `lines[].unit_price`, `lines[].discount`, `lines[].tax_rate` |
| finance | `invoice_copy_request`, `payment_reminder`, `invoice_dispute`, `invoice_correction`, `invoice_cancellation_notice` | [Notice\[InvoiceInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/finance/schemas.py) | Reference the existing bill or invoice, claimed discrepancy or replacement reference. |
| finance | `payment_receipt`, `remittance_advice` | [Extract\[PaymentInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/finance/schemas.py) | `document_date`, `amount`, `external_reference` |
| finance | `payment_request`, `payment_promise`, `payment_reversal_notice` | [Notice\[PaymentInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/finance/schemas.py) | Amount, payer, payee, expected date and reference are claims. A promise cannot establish settlement. |
| finance | `allocation_instruction` | [Extract\[AllocationInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/finance/schemas.py) | `amount` |
| finance | `statement_available`, `bank_details_change` | [Notice\[BankAccount\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/finance/metatables/__init__.py) | Institution, masked account, period or proposed change. Independent verification applies. |
| finance | `bank_transaction_notice` | [Extract\[Transaction\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/finance/banking_contracts.py) | `booking_status`, `booking_date`, `value_date`, `signed_amount`, `currency_code`, `structured_reference`, `end_to_end_reference`, `remittance_text`, `counterparty_name`, `correction` |
| sales | `customer_rfq`, `quotation_issued`, `quotation_revision`, `customer_order`, `order_change` | [Extract\[OrderInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/sales/schemas.py) | `name`, `customer_reference`, `valid_until`, `notes`, `lines[].description`, `lines[].quantity`, `lines[].unit_price`, `lines[].discount` |
| sales | `quotation_acceptance`, `quotation_decline`, `order_acknowledgement`, `order_cancellation`, `order_status_query` | [Notice\[OrderInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/sales/schemas.py) | Customer and quotation/order reference, decision or requested action. |
| purchasing | `supplier_rfq`, `supplier_quotation`, `quotation_revision`, `purchase_order`, `order_change`, `delivery_commitment` | [Extract\[OrderInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/purchasing/schemas.py) | `name`, `supplier_reference`, `expected_on`, `notes`, `lines[].description`, `lines[].quantity`, `lines[].unit_price`, `lines[].discount` |
| purchasing | `quotation_decline`, `supplier_acknowledgement`, `order_cancellation` | [Notice\[OrderInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/purchasing/schemas.py) | Supplier and RFQ/PO reference, stated response and exceptions. |
| purchasing | `goods_receipt_report`, `receipt_discrepancy` | [Notice\[Receipt\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/purchasing/metatables/__init__.py) | PO, line or SKU, recipient, quantities, unit, location and discrepancy. |
| purchasing | `service_acceptance` | [Extract\[AcceptInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/purchasing/schemas.py) | `reason` |
| purchasing | `service_acceptance_withdrawal` | [Extract\[RevokeInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/purchasing/schemas.py) | `reason` |

#### Directory, CRM and communications

| ERP family | Classification names | Expected DSPy record and canonical ERP source | Optional observed fields or identifying evidence |
| --- | --- | --- | --- |
| base | `contact_details_change`, `organization_identity_change` | [Extract\[PartyInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/base/schemas.py) | `kind`, `name`, `emails`, `phones`, `identity.first_name`, `identity.last_name`, `identity.tax_identifier`, `identity.website` |
| base | `address_change` | [Extract\[AddressInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/base/schemas.py) | `street`, `city`, `postal_code` |
| base | `affiliation_change`, `affiliation_end` | [Extract\[AffiliationInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/base/schemas.py) | `role`, `starts_on`, `ends_on` |
| base | `group_relationship_notice` | [Notice\[OperatingCompanyInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/base/schemas.py) | Named parent and subsidiary, relationship and effective date. |
| crm | `relationship_introduction` | [Extract\[ContactCreate\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/crm/models/contacts.py) | `first_name`, `last_name`, `title`, `emails`, `phones` |
| crm | `prospecting_signal` | [Extract\[LeadFields\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/crm/solution_selling/models.py) | `notes` |
| crm | `opportunity_signal`, `deal_update`, `deal_decision` | [Extract\[DealCreate\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/crm/models/deals.py) | `name`, `description`, `amount`, `currency`, `expected_closing_date` |
| crm | `meeting_invitation`, `meeting_response`, `meeting_reschedule`, `meeting_cancellation`, `interaction_summary`, `outreach_sent`, `outreach_reply` | [Extract\[InteractionFields\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/crm/models/interactions.py) | `subject`, `kind`, `status`, `scheduled_at`, `occurred_at`, `objective`, `outcome_notes`, `next_steps` |
| crm | `follow_up_request` | [Extract\[TaskCreate\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/crm/models/tasks.py) | `text`, `due_at` |
| crm | `relationship_note` | [Extract\[NoteCreate\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/crm/models/notes.py) | `title`, `text`, `occurred_at` |
| crm | `correspondence_for_review` | [Notice\[MessageFields\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/crm/emails/models.py) | Message reference, requested audience and reason. The connector preserves the original separately under CRM publication consent. |
| crm | `discovery_answer` | [Extract\[DiagnosisFields\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/crm/solution_selling/models.py) | `business_issue`, `conclusion`, `matrix` |
| crm | `assessment_evidence` | [Extract\[AssessmentFields\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/crm/solution_selling/models.py) | `pain_summary`, `power_summary`, `vision_summary`, `value_summary`, `control_summary` |
| marketing | `subscribe_request`, `withdrawal_request`, `resubscribe_request` | [Extract\[SubscriptionChange\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/marketing/schemas.py) | `state`, `evidence` |
| marketing | `subscription_acknowledgement` | [Notice\[Subscriber\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/marketing/metatables/__init__.py) | Named subscriber and reported acknowledgement. Verification of consent belongs to Marketing. |
| marketing | `mailing_reply`, `mailing_bounce`, `mailing_auto_reply` | [Notice\[DeliveryEvent\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/marketing/metatables/__init__.py) | Mailing/recipient reference, reply content or delivery failure. Retain real source evidence outside the simulation command. |
| marketing | `mailing_dispatch` | [Notice\[MailingInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/marketing/schemas.py) | Named mailing, recipient and dispatch reference. |
| collaboration | `discussion_request` | [Extract\[DiscussionInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/collaboration/schemas.py) | `name`, `description` |
| collaboration | `discussion_contribution` | [Extract\[MessageCreate\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/collaboration/schemas.py) | `body` |
| collaboration | `discussion_correction` | [Extract\[MessageEdit\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/collaboration/schemas.py) | `body` |

#### Catalog, operations and workforce

| ERP family | Classification names | Expected DSPy record and canonical ERP source | Optional observed fields or identifying evidence |
| --- | --- | --- | --- |
| catalog | `product_specification`, `service_specification`, `item_change`, `item_discontinuation` | [Extract\[ItemInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/catalog/schemas.py) | `name`, `code`, `kind`, `description`, `sale_description`, `purchase_description`, `saleable`, `purchasable` |
| catalog | `unit_or_pack_change` | [Extract\[UnitInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/catalog/schemas.py) | `name`, `code`, `description`, `factor`, `rounding_increment` |
| inventory | `dispatch_notice`, `delivery_notice`, `delivery_exception`, `transfer_request` | [Extract\[MovementCreate\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/inventory/schemas.py) | `name`, `quantity`, `reason` |
| inventory | `return_request`, `return_dispatch` | [Extract\[ReturnInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/inventory/schemas.py) | `reason` |
| inventory | `stock_count_report`, `stock_discrepancy` | [Notice\[Balance\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/inventory/metatables/__init__.py) | Item, location, date, count, expected quantity and unit. |
| inventory | `location_change_notice` | [Extract\[LocationInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/inventory/schemas.py) | `name`, `code` |
| manufacturing | `recipe_submission`, `recipe_revision` | [Extract\[BomInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/manufacturing/schemas.py) | `name`, `quantity`, `components[].quantity`, `operations` |
| manufacturing | `production_request` | [Extract\[ProductionCreate\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/manufacturing/schemas.py) | `name`, `quantity` |
| manufacturing | `production_status`, `production_exception` | [Notice\[Production\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/manufacturing/metatables/__init__.py) | Production/BOM reference, reported state, quantity, operation and exception. |
| manufacturing | `work_step_report` | [Extract\[StepFinish\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/manufacturing/schemas.py) | `minutes`, `evidence` |
| people | `employment_start`, `employment_change`, `employment_end` | [Extract\[EmployeeInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/people/schemas.py) | `start_date`, `end_date`, `job_title` |
| people | `department_change` | [Extract\[DepartmentInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/people/schemas.py) | `name`, `description` |
| people | `staffing_request` | [Notice\[StaffInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/people/schemas.py) | Named employee, company, project/task and requested assignment. |

#### Commerce, reporting and Settings

| ERP family | Classification names | Expected DSPy record and canonical ERP source | Optional observed fields or identifying evidence |
| --- | --- | --- | --- |
| commerce | `storefront_change_request` | [Extract\[SiteInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/commerce/schemas.py) | `name`, `slug`, `body` |
| commerce | `service_offer_enquiry`, `service_offer_change_request` | [Extract\[OfferInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/commerce/schemas.py) | `name`, `description`, `unit_price` |
| commerce | `checkout_confirmation`, `checkout_query` | [Notice\[Checkout\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/commerce/metatables/__init__.py) | Site, customer, checkout and order references, items and reported status. |
| commerce | `portal_access_request` | [Notice\[GrantCreate\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/commerce/schemas.py) | Site, customer and requested access. Exclude secrets. |
| reporting | `report_request` | [Extract\[DefinitionInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/reporting/schemas.py) | `name`, `kind`, `search` |
| reporting | `report_result_notice`, `report_discrepancy` | [Notice\[Run\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/reporting/metatables/__init__.py) | Named definition, run or period, metric and claimed discrepancy. |
| reporting | `schedule_change_request` | [Extract\[ScheduleInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/reporting/schemas.py) | `name`, `interval_minutes` |
| settings | `configuration_request` | [Notice\[base.SettingsInput\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/base/schemas.py) | Name the Base setting and requested change. Route to Base when it owns the setting. |
| settings | `module_access_request` | [Notice\[EnvironmentModuleActivation\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/user_preferences/metatables/__init__.py) | Requested module, person and access. Environment activation comes from administrator policy. |
| settings | `connector_issue` | [Notice\[ConnectorInstallation\]](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/user_preferences/metatables/__init__.py) | Named installation, symptom and time. Omit credentials. |

### Examples of the record selected at step 3

The second column is the LLM’s subject classification. GoogleConnector uses it to select the third column **before** sending the subject and body. The JSON fragments show just the optional `record` fields. The full result also carries its classification, source facts and evidence.

| Subject and selected body | Classification | Expected record | Fields supported by this body |
| --- | --- | --- | --- |
| Inbox, “Supplier quote Q-850”. The supplier writes “Our reference Q-850. We offer 12 pumps at EUR 80 each.” | `purchasing.supplier_quotation` | `Extract[purchasing.OrderInput]` | `{"supplier_reference":"Q-850","lines":[{"description":"pumps","quantity":"12","unit_price":"80"}]}`. EUR is a source fact for currency lookup. Delivery date and discount are unknown. |
| Sent, “Quote for your RFQ-26”. We write “Valid through 2026-12-31. Your reference RFQ-26.” | `sales.quotation_issued` | `Extract[sales.OrderInput]` | `{"customer_reference":"RFQ-26","valid_until":"2026-12-31"}`. The Sales team can link the communication to its quotation. |

### Worked model binding for a supplier invoice

Finance already uses `InvoiceInput` with nested `LineInput` for invoice data, `InvoiceCreate` for the standalone create endpoint and `InvoiceUpdate` for edits. A valid email may contain a date and a single line while providing none of the ERP IDs required to save. The shared package publishes **one optional extraction view** of its existing model, named `InvoiceExtract`, the concrete `Extract[finance.InvoiceInput]` binding from the registry. DSPy and ERP mail intake use that exact class. Finance derives the view from its canonical field definitions and shares its value validators with the strict inputs. A connector-authored copy of invoice fields would allow the two sides to drift. [Finance schemas](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/finance/schemas.py) · [Finance HTTP bindings](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/api/erp/finance/main.py) · [Pydantic optional model derivation](https://docs.pydantic.dev/latest/examples/dynamic_models/)

| Part of the bill assertion | Requiredness and ownership |
| --- | --- |
| `classification`, `record`, `source_facts`, `evidence` | Required on `BillAssertion`. The discriminator must be `finance.vendor_bill`. `record` is an `InvoiceExtract` instance. `source_facts` is a typed `InvoiceFacts` instance. Evidence must identify a real supplied passage supporting the class and each populated fact. |
| `record.document_date`, `record.due_date`, `record.lines` | Optional on extraction. Preserve the canonical date type, the 100-line maximum and original order. Check date ordering when both dates exist. An unavailable line section is unknown. |
| Each item in `record.lines` | An optional projection of `LineInput`. Its `description`, `quantity`, `unit_price`, `discount` and `tax_rate` may each be absent. Validate supplied values with Finance’s rules for nonempty descriptions, decimal strings, positive quantities and percentage bounds. Each returned line needs at least one evidenced value. |
| `source_facts` | Optional typed fields for supplier name, kind and tax identifier, buyer name, currency code, invoice number, PO reference and printed total. Finance compares these with resolved identities and calculated totals. The printed supplier number and the ERP’s internal `name` can differ. |
| ERP-owned values | The extraction schema excludes `name`, `kind`, `party_uid`, `operating_company_uid`, `currency_uid`, operator `notes`, `request_uid` and `expected_version`. After verifying issuer and buyer, the Inbox bill workflow supplies `kind="vendor"`. Finance or the reviewer supplies the internal reference, resolved IDs and command metadata. |

Every optional extraction field accepts omission or `null` and defaults to `None`, including fields inside lines. Normalize both representations to “unobserved” for review. Preserve explicit zero as a value needing evidence. The extraction view must suppress the strict model’s write-time defaults, including customer kind, an empty line list, quantity `"1"` and monetary or percentage `"0"`. Never fill a missing due date from the issue date. Nullable fields still enforce their constraints whenever a value is present. Set `extra="forbid"` throughout. Projection tests must cover validators defined in Python as well as constraints visible in JSON Schema.

The example serializes a single typed bill candidate with its supplier, field citations, object decisions and one pending due-date issue. [Stored review example](#supplier-invoice-with-a-missing-due-date) Validate the completed independent bill with `InvoiceCreate`. A PO-backed bill uses Purchasing’s `BillInput` and receipt-guarded command. [Purchasing bill command](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/api/erp/purchasing/main.py)

## Classification catalogue

Read the column for the message’s stream. It describes who is acting and lists exactly the classes permitted for that stream. The names in these columns are the shared registry’s classification keys. For example, `finance.vendor_bill` describes an incoming supplier bill and `finance.customer_invoice` describes our outgoing customer invoice. Both refer to Finance’s existing `Invoice` model. Its `kind` field distinguishes `vendor` from `customer`. Some communications genuinely run both ways. For `finance.payment_reminder`, retain the stream and who is chasing whom. The catalogue contains 111 distinct classes across 14 families. The three Sent-specific activities for outreach, mailing dispatch and subscription acknowledgements describe our communications.

An Inbox vendor bill can result in a new Finance invoice with `kind="vendor"`. A Sent customer invoice is evidence that we sent an invoice. Verify the existing receivable by issuer, customer and document reference. A notice or a request about another record is its own event. Finding the invoice named in a dispute does not resolve the dispute. The owner must decide which business action, if any, applies to that event.

For example, an Inbox subject batch can return `{"id":7,"decision":"inspect","classes":["finance.vendor_bill"]}` for “Invoice 4711”. If the body asks “Please send another copy of invoice 4711”, the enabled Finance workflow returns `ordinary` and makes zero business writes. The registry contains a notice schema for `finance.invoice_copy_request` for future workflows.

When issuer or buyer ambiguity prevents choosing the class, retain the observed parties and return `uncertain` for the active stream. An ambiguous ERP record match also ends in **Needs review**. The candidate key can help the person identify the document. Inbox can recognize a customer asking about our invoice as a copy request, dispute or reminder. Only Sent can classify our transmission of a customer invoice. Unknown classes, wrong-stream classes, invalid evidence spans and invented fields fail validation.

### Money, buying and selling

| Family | Inbox · received message and allowed classes | Sent · our communication and allowed classes | ERP target and fields to extract |
| --- | --- | --- | --- |
| finance | Supplier bills us. `vendor_bill` | We send our invoice to a customer. `customer_invoice` | Match the legal issuer and buyer, tax IDs, invoice number, issue/due dates, currency, lines, discounts, tax, totals and cited order. An external billing platform may send the supplier’s document. For Sent, reconcile against the invoice Finance already issued. |
| finance | Counterparty asks for a copy, chases, disputes or corrects an existing document. `invoice_copy_request`, `payment_reminder`, `invoice_dispute`, `invoice_correction`, `invoice_cancellation_notice` | We ask for a copy, chase, dispute or send a correction. `invoice_copy_request`, `payment_reminder`, `invoice_dispute`, `invoice_correction`, `invoice_cancellation_notice` | Existing invoice or bill. Capture original reference, claimant, reason, amount and replacement reference if supplied. A reminder can identify a missing bill for review. |
| finance | Counterparty asks, promises, advises, acknowledges or retracts a payment, or specifies allocation. `payment_request`, `payment_promise`, `remittance_advice`, `payment_receipt`, `payment_reversal_notice`, `allocation_instruction` | We request, promise, advise, acknowledge or retract a payment, or specify allocation. `payment_request`, `payment_promise`, `remittance_advice`, `payment_receipt`, `payment_reversal_notice`, `allocation_instruction` | Payment or allocation evidence. Preserve payer, payee, stated status, dates, currency, amount, transaction reference and per-invoice breakdown. A promise, instruction or receipt email alone cannot establish a posted payment or a settled invoice. |
| finance | Bank reports activity or a counterparty requests changed payout details. `statement_available`, `bank_transaction_notice`, `bank_details_change` | We notify a counterparty of our payment details. `bank_details_change` | Bank statement, bank movement or bank account review. Identify institution, account suffix, statement period, booking reference and pending/booked wording. Changes to payout details require independent verification. Banking retains account mapping and bank-source provenance. |
| sales | Customer requests a quote or revisions, or accepts or declines our quote. `customer_rfq`, `quotation_revision`, `quotation_acceptance`, `quotation_decline` | We issue or revise our quote to a customer. `quotation_issued`, `quotation_revision` | Sales quotation. Identify customer, seller, quote reference, validity, SKUs/services, quantities, units, prices, terms and decision. A request for a quote can also warrant a CRM follow-up. |
| sales | Customer places, changes, cancels or asks about their order. `customer_order`, `order_change`, `order_cancellation`, `order_status_query` | We acknowledge the customer’s order, communicate a change or cancellation, or ask for its status. `order_acknowledgement`, `order_change`, `order_cancellation`, `order_status_query` | Sales order and its lines. Extract customer PO, seller’s reference, ship-to, requested dates and changed lines. Resolve an existing order before proposing a new one. |
| purchasing | Supplier quotes terms, revises an offer or declines our RFQ. `supplier_quotation`, `quotation_revision`, `quotation_decline` | We request a supplier quote, ask for revisions or decline a supplier offer. `supplier_rfq`, `quotation_revision`, `quotation_decline` | Purchasing RFQ or order. Extract our buying company, vendor, RFQ reference, offered quantities, purchase units, prices and validity. A supplier’s quote supplies terms on the purchasing side. |
| purchasing | Supplier acknowledges our PO, proposes a change or cancellation, or promises delivery. `supplier_acknowledgement`, `order_change`, `order_cancellation`, `delivery_commitment` | We issue, change or cancel our PO. `purchase_order`, `order_change`, `order_cancellation` | Purchase order and lines. Capture buyer-issued PO, vendor reference, ordered versus promised quantities, dates and exceptions. A PO from a customer buying from us belongs to Sales. |
| purchasing | Receiving team or service owner reports acceptance, withdrawal or a discrepancy on our PO. `goods_receipt_report`, `service_acceptance`, `service_acceptance_withdrawal`, `receipt_discrepancy` | We tell the supplier what we received, accepted or disputed. `goods_receipt_report`, `service_acceptance`, `service_acceptance_withdrawal`, `receipt_discrepancy` | Purchase receipt and order line. Identify PO, line, product or service, who received or accepted it, date, quantity and exceptions. Distinguish supplier dispatch from a receiver’s report. |

Finance supports independent drafts and a separate posting action. Purchasing can create a single bill for a fully received order under its own guards. The internal Finance reference is unique. Keep the supplier’s invoice number in the intake evidence separately from that reference. [Finance concepts](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/docs/finance/concepts.md) · [Finance API](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/docs/finance/api.md) · [Purchasing rules](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/docs/purchasing/concepts.md)

### Identity, customer relationships and communications

| Family | Inbox · received message and allowed classes | Sent · our communication and allowed classes | ERP target and fields to extract |
| --- | --- | --- | --- |
| base | A party tells us their details changed. `contact_details_change`, `organization_identity_change`, `address_change` | We communicate changed party details. `contact_details_change`, `organization_identity_change`, `address_change` | Directory person, business entity or address. Extract named subject, explicit old/new details, legal identifiers, effective date and address type. A signature is a matching hint. |
| base | A party reports a change to an existing affiliation or describes a group relationship. `affiliation_change`, `affiliation_end`, `group_relationship_notice` | We report a change to an existing affiliation or describe a group relationship. `affiliation_change`, `affiliation_end`, `group_relationship_notice` | Person–organization role or possible parent/subsidiary link. Keep person, organization, role, dates and stated relationship. A customer’s subsidiary can be an external organization. Internal operating-company setup stays with Base. |
| crm | A prospect or customer makes an introduction, signals interest or communicates a deal update or decision. `relationship_introduction`, `prospecting_signal`, `opportunity_signal`, `deal_update`, `deal_decision` | We introduce a relationship, communicate a deal update or convey our decision. `relationship_introduction`, `deal_update`, `deal_decision` | Contact, CRM company, Lead or Deal evidence. Extract participants and roles, commercial need, indicative value, currency, timing and expressed decision. Pipeline position and ownership need CRM context. |
| crm | A participant invites us, responds to us or shares a meeting change or summary. `meeting_invitation`, `meeting_response`, `meeting_reschedule`, `meeting_cancellation`, `interaction_summary` | We invite, respond, reschedule, cancel or summarize a meeting. `meeting_invitation`, `meeting_response`, `meeting_reschedule`, `meeting_cancellation`, `interaction_summary` | Planned or reported Interaction. Capture organizer, participants, date, timezone, external event UID if supplied, and outcome. An invitation cannot establish attendance. Deduplicate against a separately submitted Calendar event. |
| crm | Someone asks us to act or provides relationship context. `follow_up_request`, `relationship_note`, `correspondence_for_review` | We ask someone to act, promise follow-up or share relationship context. `follow_up_request`, `relationship_note`, `correspondence_for_review` | Follow-up task, Contact/Deal note, or selected email history. Extract requested action, due wording, relationship and short supporting passage. Saving shared correspondence retains its explicit audience and review. |
| crm | Prospect answers a question, describes a need or replies to our outreach. `discovery_answer`, `assessment_evidence`, `outreach_reply` | We send outreach or relay an explicitly attributed discovery answer or assessment observation. `discovery_answer`, `assessment_evidence`, `outreach_sent` | Interaction diagnosis, Deal assessment, or an enrolled participant’s progress. Extract question/answer, stakeholder, reported pain, decision role, explicit reply and cited thread. Sequence progression requires the existing enrollment, step and owner’s outcome rules. |
| marketing | A subscriber asks to opt in, stop or rejoin. `subscribe_request`, `withdrawal_request`, `resubscribe_request` | We acknowledge the subscriber’s request. `subscription_acknowledgement` | Subscriber and communication preference. Extract person, address, requested scope, exact consent or withdrawal wording and date. Correlate a real request with the Base person and Marketing subscription. |
| marketing | A recipient replies or an identifiable mailing generates a bounce or automatic response. `mailing_reply`, `mailing_bounce`, `mailing_auto_reply` | We send a mailing message correlated to the mailing and recipient. `mailing_dispatch` | Mailing, recipient and proposed delivery-event evidence. Correlate an identifiable mailing and recipient. Distinguish substantive replies, delivery failures and out-of-office notices. A sales enquiry in a mailing reply can separately merit a CRM follow-up. |
| collaboration | A participant asks to discuss, contributes or corrects a contribution. `discussion_request`, `discussion_contribution`, `discussion_correction` | We ask to discuss, contribute or send a correction. `discussion_request`, `discussion_contribution`, `discussion_correction` | Shared or project discussion and message. Extract topic, named discussion/project, proposed contribution and stated audience. A private reply requires explicit publication review for the chosen audience. |

Marketing currently captures mailings locally and records simulated outcomes. Real Gmail replies need the proposed production handoff. A Sent mailing or subscription acknowledgement records our communication only. Sending our own unsubscribe request to a vendor does not change a subscriber in our ERP. Actual mailbox evidence must retain its source, and email cannot establish opens or clicks. A newsletter received from someone else is ordinarily `no_erp_event`. [CRM concepts](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/docs/crm/concepts/index.md) · [Marketing rules](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/docs/marketing/concepts.md) · [Marketing reply and CRM ownership](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/engineering/architecture/adr/0004-crm-outreach-sequences-and-marketing-replies.md)

### Products, stock, production and delivery

| Family | Inbox · received message and allowed classes | Sent · our communication and allowed classes | ERP target and fields to extract |
| --- | --- | --- | --- |
| catalog | Supplier or product owner sends us a specification or change. `product_specification`, `service_specification`, `item_change`, `item_discontinuation`, `unit_or_pack_change` | We communicate a specification, change or discontinuation. `product_specification`, `service_specification`, `item_change`, `item_discontinuation`, `unit_or_pack_change` | Catalog item, product, service or unit. Capture manufacturer/vendor SKU, description, category, unit, pack factor, effective date and source. Quoted prices belong to commercial documents. Existing unit definitions have immutability rules. |
| inventory | Supplier, carrier or customer tells us about a shipment, exception or return. `dispatch_notice`, `delivery_notice`, `delivery_exception`, `return_request`, `return_dispatch` | We tell a customer or supplier about a shipment, exception or return. `dispatch_notice`, `delivery_notice`, `delivery_exception`, `return_request`, `return_dispatch` | Stock movement evidence. Extract sender/recipient roles, order or tracking reference, item, quantities, units, locations, dates, and whether goods are planned, dispatched, delivered or returned. Carrier delivery alone does not complete a warehouse receipt. |
| inventory | Someone requests a transfer or reports a count, discrepancy or location change to us. `transfer_request`, `stock_count_report`, `stock_discrepancy`, `location_change_notice` | We request a transfer or report our observation to someone else. `transfer_request`, `stock_count_report`, `stock_discrepancy`, `location_change_notice` | Movement, balance comparison or location review. Extract company, products, units, origin/destination, observation date and counted amount. Ledger entries, reservations and on-hand balances derive from Inventory commands. |
| manufacturing | Plant, subcontractor or engineer sends a recipe, work request or production report. `recipe_submission`, `recipe_revision`, `production_request`, `production_status`, `work_step_report`, `production_exception` | We communicate a recipe, request work or report production progress or an exception. `recipe_submission`, `recipe_revision`, `production_request`, `production_status`, `work_step_report`, `production_exception` | BOM, components, production order or work step. Extract output, recipe revision, input quantities/units, operation order, batch/order reference, minutes and reported issue. The module governs activation, reservation, step sequence and batch completion. |
| people | Employee, manager or HR representative reports a workforce event or requests staffing. `employment_start`, `employment_change`, `employment_end`, `department_change`, `staffing_request` | We communicate an employment or department event or request staffing. `employment_start`, `employment_change`, `employment_end`, `department_change`, `staffing_request` | Employee, department or staffing evidence. Extract Base person, employing operating company, dates, role, department and project/task reference. External contact job changes normally belong to Base affiliations. |

The handoff paths preserve a useful distinction. A supplier’s dispatch, the warehouse’s stock movement and the buyer’s service acceptance can all reference the same order. Each describes a different action by a different party. [Inventory movements](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/docs/inventory/concepts.md) · [People decisions](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/docs/people/concepts.md) · [Manufacturing batches](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/docs/manufacturing/concepts.md)

### Commerce, reports and administration

| Family | Inbox · received message and allowed classes | Sent · our communication and allowed classes | ERP target and fields to extract |
| --- | --- | --- | --- |
| commerce | A customer enquires about an offer or a stakeholder requests a storefront or offer change. `storefront_change_request`, `service_offer_enquiry`, `service_offer_change_request` | We request a change to our storefront or offer from its operator. `storefront_change_request`, `service_offer_change_request` | Website or service offer. Capture site, service, offer reference, dates and requested terms. The merchant verifies current publication and price. |
| commerce | Our storefront notifies us about a checkout, or a customer asks about checkout or access. `checkout_confirmation`, `checkout_query`, `portal_access_request` | We confirm a checkout to a customer or enquire about an existing checkout. `checkout_confirmation`, `checkout_query` | Checkout or portal-access enquiry. Match site, customer and order reference. Grant issuance belongs to the merchant. Exclude bearer codes, passwords and tokenized links from extraction. Checkout payment status comes from Finance. |
| reporting | Someone requests a report, shares results, flags a discrepancy or asks for a new cadence. `report_request`, `report_result_notice`, `report_discrepancy`, `schedule_change_request` | We request or share a report, flag a discrepancy or ask for a new cadence. `report_request`, `report_result_notice`, `report_discrepancy`, `schedule_change_request` | Saved report, run or schedule. Capture named report, commercial/operations kind, period, run reference and requested cadence. Match against the creator’s permitted records. An emailed spreadsheet is external evidence and cannot populate a verified run. |
| settings | Someone asks us to change configuration, grant access or investigate a connector. `configuration_request`, `module_access_request`, `connector_issue` | We ask the responsible administrator for a change or report a connector issue. `configuration_request`, `module_access_request`, `connector_issue` | Administrative triage only. Extract named module, connector or setting and a short issue description. An administrator independently verifies the request. Omit access codes and credentials. |

**Proposed reporting for mail outside supported workflows.** The current worker skips these messages. The catalogue reserves `business_unmapped` with a separate `observed_kind` so a reviewer can distinguish a credit note from a payroll slip. Initial values are `credit_note`, `debit_note`, `pro_forma_invoice`, `refund_request`, `expense_claim`, `payroll_document`, `tax_filing`, `contract_for_signature`, `support_ticket` and `other_business`. For the last value, preserve a short document description when the audience permits it. A pro forma invoice must not produce a vendor bill. A refund request about a named checkout can carry an existing checkout reference while its unsupported refund action remains unmapped. Personal conversation, generic promotions, spam and unrelated automatic notices produce the extraction signal `no_erp_event` and finish as **Skipped**. Sensitive or out-of-scope evidence can be discarded at the connector.

## Coverage of the ERP concept map

The inventory below uses the exact IDs from the ERP frontend working tree on 23 November 2026. It lists 109 email-relevant or contextual concepts across 13 business modules plus Settings. **Email subject matter** means the mail can explicitly concern this concept. **Matching context** identifies facts used to resolve the event or referenced record. **ERP-controlled** means the ERP produces or configures the concept. Mail can request administrative review or refer to a known record in any column. Only an owner command can establish a change. A dash means the inventory has no entry in that column.

| ERP area | Email subject matter | Matching context | ERP-controlled |
| --- | --- | --- | --- |
| Base / Business Directory | `person`, `organization`, `affiliation`, `address` | `directory-record`, `customer`, `supplier`, `operating-company`, `parent-company`, `subsidiary`, `country`, `subdivision`, `currency`, `language` | `shared-defaults`, `personal-preferences`, `number-sequence`, `issued-number`, `base-change` |
| CRM | `contact`, `company`, `lead`, `deal`, `interaction`, `follow-up`, `note`, `email`, `assessment`, `diagnosis`, `progress` | `thread`, `owner`, `tag`, `pipeline`, `stage`, `profile`, `sequence`, `step`, `outcome`, `participant`, `calendar-event`, `submitted-contact` | `activity`, `prompt`, `prompter`, `step-prompt`, `transfer`, `source-connection`, `transfer-row`, `source-match`, `crm-defaults` |
| Catalog | `item`, `product`, `service`, `unit` | `category`, `unit-group` | — |
| Sales | `quotation`, `sales-order` | `sales-line` | — |
| Finance | `invoice`, `bill`, `payment`, `allocation`, `bank-account`, `bank-statement`, `bank-movement` | `invoice-line`, `bank-alias` | `posting`, `bank-source`, `bank-review` |
| People | `employee`, `department` | — | — |
| Collaboration | `discussion`, `project-discussion`, `message` | — | `revision` |
| Marketing | `subscriber`, `delivery-event` | `mailing`, `recipient` | — |
| Inventory | `movement`, `location` | `stock-item`, `balance` | `entry` |
| Purchasing | `purchase-quote`, `purchase-order`, `purchase-receipt` | `purchase-line` | — |
| Manufacturing | `bom`, `production`, `work-step` | `component` | — |
| Website and commerce | `website`, `offer`, `checkout`, `portal-access` | — | — |
| Reporting and automation | `report`, `run`, `schedule` | `commercial-report`, `operations-report` | `report-step` |
| Settings | — | `module`, `connector` | `module-activation`, `menu-preferences` |

To reproduce the inventory, start at `documentation/erp/relationship-map/catalog.mjs` in the companion ERP frontend. Follow its 15 imported area catalogues and compare their `concepts` arrays with the table. The relationship-map files were present in the local working tree at review time. The backend’s module registry, domain models and owner rules provide the independent check. When a concept or class changes, update its coverage, admission rules, examples and taxonomy version together. Keep prior decisions readable under the version that produced them. [ERP module registry and handoffs](https://github.com/MainSequenceCorp/MainSequenceERPAPI/blob/main/src/erp/modules.py) · [ERP domain models](https://github.com/MainSequenceCorp/MainSequenceERPAPI/tree/main/src/erp)

## Identity resolution and delivery

1. **Collect source facts.** GoogleConnector retains the Environment, installation, enrolled actor, account, source stream, grant/binding generation, Gmail message and optional MIME part. The model returns role-labelled *mentions* such as seller, buyer, payer, employee or requester, literal document references, decimal amounts, dates and evidence locators. The connector fixes the source stream before inference. Timezone, units and business-party roles can remain uncertain. Treat the envelope sender, forwarded author and named legal issuer as independent identities.
2. **Match within the authorized scope.** The receiving module resolves active Base identities and its own documents. Prefer exact scoped identifiers, corroborated legal identifiers or existing approved source mappings. Cross-check company, party role, currency and order references. Directory checks exact registered names and corroborating identifiers when supplied. A complete bill additionally identifies the buyer, currency, invoice reference and terms. Return unique, ambiguous, unmatched, or conflicting with reasons. A body saying “we paid” identifies a claim even when the corresponding payment cannot be found.
3. **Separate duplicate delivery from duplicate business documents.** Use a stable source key per Environment, installation, account, Gmail message, evidence part and assertion, with an evidence hash to detect change. Grant/binding generations fence authorization separately. Retrying a message, changing the model or reconnecting the same account must not create another bill. Across forwards or mailboxes, compare resolved supplier, buyer and supplier invoice number, then currency, date, lines, amount and document hash. Different amounts under the same reference require review. Respect each source’s audience when linking evidence.
4. **Verify each owner's result.** Execute the authorized operations in dependency order. Keep the source reference, audience, evidence hash, contract version, per-object result and both ERP IDs for a new-party bill. Mark **Automatically classified** only when the unattended import confirms the intended primary insert. A human-supplied resolution leads to **Created after review** when the primary record is confirmed. The enabled multi-object writers commit prerequisites and the primary record in the same guarded transaction. An existing evidence receipt cannot satisfy a dependency on a business record.
5. **Keep follow-on effects explicit.** A CRM follow-up and a People staffing decision have different owners. A request to unsubscribe belongs to Marketing even if it arrives in a sales conversation. When evidence supports two destinations, each receives only its relevant excerpt under its own admission. If an enabled destination fails to respond after authorized retries, the event ends as **Processing failed**.

## Worked decisions

| Stream | Subject | Evidence in this message | Classification and owner outcome |
| --- | --- | --- | --- |
| Inbox | “Invoice 4711” | Supplier A attaches its EUR 240 invoice addressed to our operating company for a fully received PO. | `finance.vendor_bill`. Verify supplier, buyer, dates, lines and totals. Execute Purchasing’s bill command for the matched order. **Automatically classified** once the returned order’s `bill_uid` identifies the new Finance vendor bill. |
| Sent | “Invoice 4711” | Our billing team sends our invoice to customer A. | `finance.customer_invoice`. **Already exists** when Finance confirms the issued receivable. A missing or conflicting match **needs review**. |
| Inbox | “Re: Invoice 4711” | A customer returns our PDF and says “The quantity billed is wrong.” | `finance.invoice_dispute`. **Needs review** for the disputed quantity. Matching the referenced receivable only identifies the invoice in question. |
| Inbox | “Invoice 4711” | “Could you send us another copy? We never received it.” | `finance.invoice_copy_request`. Look up the referenced invoice for the customer. |
| Sent | “Fwd: Invoice 4711” | A colleague forwards the supplier’s PDF internally with “FYI”. | Skip the FYI. If an authorized process already holds the bill and the message explicitly requests follow-up, review that request separately. |
| Inbox | “Order confirmation” | Supplier writes “We accept your PO 850 and will ship Friday.” | `purchasing.supplier_acknowledgement`. Capture promised delivery. A separately issued supplier invoice can produce a second assertion. |
| Sent | “Order confirmation” | We tell our customer “We accept your PO 850 and will ship Friday.” | `sales.order_acknowledgement`. Link what we promised to the customer’s Sales order. |
| Inbox | “Payment confirmation” | Customer writes “We plan to transfer EUR 240 on Friday.” | `finance.payment_promise`. Capture the future date. Finance verifies actual settlement. |
| Inbox | “Re: November campaign” | “Please remove me from the mailing list. I would still like a call about my order.” | `marketing.withdrawal_request` and `crm.follow_up_request`. Correlate subscriber and contact separately. |
| Sent | “Re: November campaign” | We tell the recipient “We received your unsubscribe request.” | `marketing.subscription_acknowledgement`. The subscriber’s request and Marketing’s current status have their own sources. |
| Inbox | “As discussed” | Subject gives no business clue. | Return `uncertain`. The body stays unopened. A genuine invoice with this subject can be missed. |
| Inbox | “Lunch on Friday?” | Ordinary personal subject. | Return `skip`. Zero body, attachment and ERP reads. |

## Acceptance criteria

These criteria cover the implemented workflows and future destination bindings. Local automated checks cover the registered types, subject routing, encrypted review, confirmed ERP writes, replay, and the Finance and Purchasing examples above. Corpus evaluation, model costs, and live provider verification remain open.

- Verify every LLM call uses a DSPy predictor with a typed output. Check every enabled class against its owner’s pinned contract. For every registered class, verify that DSPy and the destination load the same specialized type and schema version. The subject-only fixture must select exact class keys. The extraction fixture must receive the subject and body and bind the expected result type before invocation. An incompatible version or absent type blocks delivery.
- Check every allowed `(stream, classification)` in the 14-family catalogue resolves to exactly one registered type. Exercise representative partial objects per owner, including Sales and Purchasing quotations with the same subject, CRM meeting versus task, and a Settings request that yields only a notice. For a contradictory body, confirm rebinding selects the new owner type and never writes the first guessed record.
- For every stream and class, walk the pinned output schema recursively, including lists, nested models and each supported union variant. Verify that every reachable ERP object has match and create rules or an explicit owner-defined reference-only purpose. Fail registration on an unmapped path. For each create-capable object, exercise a unique existing match, no match with complete creation facts, competing matches and a missing creation fact. Run the same cases on a nested list element as on the primary object.
- Import a Purchasing order with two lines referring to the same new Catalog item. With complete evidence, verified unit and category, and authorized writes, expect one new item, its UID in both lines and an automatically inserted order. Remove an unresolvable required category and expect one pre-write review identifying the item and both affected lines.
- Import a complete independent supplier bill. Assert that Finance returns a new invoice UID, that the stored invoice has vendor kind, draft state, expected parties, lines and amounts, and that the only outcome is **Automatically classified**. Replay the delivery and verify the same UID and outcome. A second email carrying the identical bill ends as **Already exists**. Omit an optional field and expect the insert to succeed. Omit the required due date or supply conflicting issuer evidence and expect only **Needs review** with zero inserted invoices.
- Run S-4711 with an identified new issuer, all required attributes and due date present. Assert one Base party, one Finance bill pointing to that party, zero review records and **Automatically classified**. Remove only the due date and expect exactly one issue on `bill:/record/due_date`, zero supplier questions and zero writes while it is pending. Submit the verified date and expect both creates once with **Created after review**.
- With a complete bill and two plausible suppliers, expect just the identity question. With an ambiguous supplier and missing date, expect two issues on one review. Resolving one leaves a single question. On resolution to an existing supplier, expect zero Base creates. If the bill is a verified duplicate, expect zero creates. Cover archived matches, conflicting PO suppliers, unavailable write permissions and changes in grants or evidence.
- Race two imports of different bills for the same verified new supplier. They must reuse one confirmed party or stop for reconciliation. Simulate owner transaction rejection, a connector restart and a lost response after the atomic commit. Preserve verified UIDs, block blind retries of unknown writes and resume only unfinished work. Completing a reviewed bill never counts as an unattended insert.
- Round-trip the stored two-object example as `ReviewRecord` with a `BillAssertion` candidate. Reject a dangling link, cycle, duplicate producer, invalid destination field or wrong owner UID type. Reject a different stream’s class, a wrong owner type, an unavailable contract version, a bad passage hash, an invalid span and an uncited populated field. Validate the partial invoice through the DSPy adapter and ERP validation using a fixture model response. Verify omitted and null fields stay unknown, explicit zeros survive, and nested lines do not acquire defaults. Reject extra fields, ERP IDs supplied by the model, invalid decimals, nonpositive observed quantities, reversed date pairs and invalid evidence spans. Verify that the same incomplete document fails strict creation and that a reviewed, completed draft passes the existing owner command.
- Compare routing and final classes against a human-reviewed corpus containing ordinary mail, sparse and misleading subjects, multilingual invoices, invoices embedded in bodies, multiple documents, credit notes, forwarding, corrections, purchase orders in both directions, and unrelated mail from known suppliers. Measure subject-stage misses separately from body-stage errors and unresolved identities.
- Report counts of subjects sent, bodies fetched, excerpts sent, attachment pages sent, and tokens per confirmed invoice. Inspect the actual model requests. A skipped subject triggers zero body fetches. An uncertain subject triggers zero automatic body fetches under the default policy. Neither pass discloses other messages, unrelated attachments or records from another enrollment.
- Run “Invoice 4711” through both streams. Inbox may contain the supplier’s bill or a customer’s request for a copy. Sent can identify our existing customer invoice. Check that reference-only mail and a supplier PDF forwarded for information produce zero new invoices. Reject the opposite stream’s invoice class.
- Verify an Inbox-only enrollment sends zero Sent subjects or content to the model, including our replies in an Inbox thread. Cover drafts, messages in both built-in views, self-mail, billing platforms and authorized aliases. Enabling Sent later must honor its own start time and processing a message twice must preserve one business assertion.
- Verify accurate separation of supplier bill, customer invoice, reminder, payment promise and unsupported credit note. Exercise unmatched parties, duplicate forwards, conflicting totals, unsupported currencies and partially received POs. No case should silently bypass Finance’s calculation or Purchasing’s receipt guards.
- Simulate a lost Finance create response. Verify the original request UID against the stored invoice before retrying. If the read also fails, expect **Processing failed** with the write outcome unknown.
- Replay identical Gmail changes, interrupted batches and multiple deliveries. Switch off the installation or revoke access between stages and just before a write. Verify no unauthorized reads or writes, no duplicate drafts, and no cross-audience evidence disclosure.
- Review precision, recall, model cost per inserted record and reviewer corrections by class before enabling another destination. Adding a classifier key alone grants no destination capability.

**Consequence.** The LLM can classify mail across the ERP while each organization enables only the classes it needs. GoogleConnector controls exactly which record type the LLM may return for each class. Vague or misleading subjects can hide relevant mail. Manual selection of a skipped message for this importer remains a proposed extension.
