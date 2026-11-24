# ADR 0004 · Schedule email object extraction with one GoogleConnector Job

**Status** Implemented locally · **Date** 24 November 2026

[ADR 0006](0006-use-platform-models-for-mail-imports.md) supersedes the installation-wide model selection and single scheduled processing run. Its per-owner workers retain the stream checkpoints described here.

## Decision

GoogleConnector declares one platform Job per Environment, **Google email object extraction**. The workflow sets one daily UTC run time, initially **00:00 UTC**. Mailbox owners turn automatic extraction on or off separately for each Inbox or Sent stream and ERP destination. The same Job serves Finance and Purchasing and uses the enabled classifications from ADR 0002. Adding a mailbox or an ERP classification leaves the platform Job count at one. [Workflow declaration](../../.mainsequence/workflows/connector.yaml) · [Email import contracts and enabled operations](0002-email-to-erp-concepts.md#implemented-workflows)

BankingConnectors provided the reference implementation. Its `transaction-sync` Job retrieves **bank transactions** on behalf of subscribed accounts. The platform runs its scheduled command with `--sync`. During deployment the same entry point receives no arguments and calls a private readiness endpoint. Banking owns provider access, consent and account checkpoints. GoogleConnector adopts this scheduling and identity boundary and keeps Gmail extraction and ERP delivery in the connector API. [Banking workflow](https://github.com/MainSequenceCorp/BankingConnectors/blob/main/.mainsequence/workflows/connector.yaml) · [Banking Job](https://github.com/MainSequenceCorp/BankingConnectors/blob/main/jobs/transaction_sync.py) · [Banking schedule decision](https://github.com/MainSequenceCorp/BankingConnectors/blob/main/docs/adr/0003-scheduled-bank-transaction-sync.md)

## What the mailbox owner controls

In **Settings → Connectors → Google Workspace → Configure**, open the destination’s email import, select **Inbox** or **Sent**, and choose **Automatic extraction**. The start date limits how far back Gmail may be read. Enabling a new enrollment defaults to daily. An owner who chooses Off can still use **Check now** and resolve existing reviews. **Disable import** closes the enrollment. Changing the schedule uses a revision check and preserves the selected message scope, pending work, and last completed checkpoint. [Configuration form](../../web/MailImport.tsx) · [Enrollment API](../../api/app/mail.py)

A daily check covers messages from the saved checkpoint up to the workflow boundary, excluding the upper bound. With the default schedule, a Job starting at 00:07 still uses 00:00 as its cutoff. To run at 07:30 UTC instead, set the workflow expression to `30 7 * * *`. The platform trigger, local launcher, next-check display and Gmail windows use that declaration. A manual check can advance the same checkpoint through the time of the check. Former weekly enrollments keep their checkpoints with automatic checks off until their owner chooses daily.

## How the Job selects its analysis model

An organization administrator opens **Email imports → Import settings**, selects an **Analysis model**, and chooses **Save analysis model**. When an import is missing its model, **Choose analysis model** opens the same settings directly and saving returns to that Inbox or Sent import. **New model profile** registers an immutable combination of a DSPy provider identifier, its exact model identifier, and a thinking level. **Provider default** leaves the reasoning setting to the provider. **Off** explicitly requests disabled reasoning. The connector checks that DSPy can build the request offline. Provider access and model availability are checked by the provider at execution. [Job settings form](../../web/MailJobSettings.tsx) · [Settings API](../../api/app/mail_job_settings.py)

`MailExtractionJobConfig.model_profile_uid` is a required database foreign key to `MailModelProfile`. The Environment and installation participate in the key. Each installation has one saved configuration with a version for concurrent edits. The profile contains model settings only. Provider credentials continue to come from the connector runtime. [Model definitions](../../src/oauth_models.py) · [Migration 0006](../../src/oauth_migrations/versions/erp_connector_google_workspace/0006_extraction_model.py)

The scheduled Job, manual checks and review re-extraction resolve the same profile. Its LLM runs both subject classification and typed extraction. The mailbox owner sees the provider, model and thinking level when enabling a stream. A changed or missing profile pauses model processing before Gmail is opened. When the owner accepts the new selection, processing resumes from the saved checkpoint and existing reviews remain available. During upgrade, the administrator selects a profile and existing owners confirm it. [Profile resolution](../../src/mail_models.py) · [Enrollment and consent](../../src/mail_import.py)

## Workflow

```mermaid
flowchart TD
    deploy["Deployment verification"] --> ready["Job calls private readiness endpoint"]
    tick["Platform Job at configured daily UTC time"] --> api["Job calls GoogleConnector with the fixed UTC boundary and a cursor"]
    api --> due{"Enrolled stream due?"}
    due -->|No| idle["Finish without opening Gmail"]
    due -->|Yes| auth["Verify current ERP admission and Google grant for the mailbox owner"]
    auth --> model{"Job model matches owner consent?"}
    model -->|No| paused["Wait for model selection or owner consent"]
    model -->|Yes| read["Read subjects in this Inbox or Sent window"]
    read --> classify{"LLM selects an enabled class?"}
    classify -->|No| skip["Skip body"]
    classify -->|Yes| typed["Read selected body and permitted PDF passages. LLM returns the DSPy-bound ERP type"]
    typed --> owner{"Owner validates identities and required fields"}
    owner -->|Complete| commit["Commit authorized objects together"]
    owner -->|Already present| existing["Confirm existing ERP record"]
    owner -->|Pending business facts| review["Save one ReviewRecord before ERP writes"]
    skip --> checkpoint["Save Gmail page or completed window"]
    commit --> checkpoint
    existing --> checkpoint
    review --> checkpoint
    checkpoint --> more{"More due work?"}
    more -->|Yes| api
    more -->|No| finish["Finish with aggregate counts"]
```

The Job submits the latest completed daily boundary and a pagination cursor. GoogleConnector reads the enrollment, owner, stream and binding from private storage. The LLM classifies the subject. DSPy supplies the expected type for the selected content. A complete new supplier and bill still create together. A missing due date still produces one question and zero business writes until resolved. [Scheduled batch](../../src/scheduled_extraction.py) · [Field evidence and invoice example](0002-email-to-erp-concepts.md#supplier-invoice-with-a-missing-due-date)

## Platform and local execution

- The Job resource key is `email-object-extraction`. Its scheduled invocation supplies `--extract`. It gets `user` access to the GoogleConnector release. The API checks the direct caller against the scheduled Job workload, Environment and release branch. The API owns Gmail and model credentials, reads and ERP delivery. The response contains only aggregate work counts, an enrollment cursor and an indication of remaining pages. [Job entry point](../../jobs/import_mail.py) · [Private API routes](../../api/app/scheduled_extraction.py)
- The deployment step `verify-extraction` runs after API deployment. Its argument-free invocation verifies that its workload can reach the private readiness endpoint and that the connector’s MetaTables bindings have the expected revision. It can run before the first mailbox is configured. Deployment verification performs zero Gmail, LLM and ERP business operations.
- In local ERP, the API checks the local due index at startup for missed work and then sleeps until the next configured daily boundary. When work is due, it launches the same entry point as a separate process with `--local`. The child uses the verified local SQLite DataSource. Hosted FastAPI replicas rely exclusively on the platform scheduler. The browser can be closed in both environments. [Local launcher](../../api/app/main.py)
- Migration `0005` indexes the next eligible check on the existing work table. Existing enabled enrollments default to daily at their current checkpoint. Disabled enrollments and review rows remain outside the due query. [Migration](../../src/oauth_migrations/versions/erp_connector_google_workspace/0005_mail_schedule.py) · [Indexed storage](../../src/mail_work.py)

## Catch-up, retries and review

Each API call handles at most one Gmail page for one enrollment. The Job gives the other due enrollments a turn before returning for additional pages. It freezes the UTC cutoff for the invocation. The connector retains the exact window end and Gmail cursor until the window completes. Subsequent missed windows run oldest first. Switching Off immediately removes the enrollment from scheduled selection.

A versioned lease coordinates the scheduled and manual runners. Stable message and event IDs support replay. An enrollment-level provider or authorization failure leaves the unread window pending, defers that enrollment, and allows the Job to visit the others. Individual extraction failures retain their existing message checkpoints. The Job reports deferred reads as a failed run. A business review with a successfully stored candidate counts as handled. Only confirmed ERP writes count as **Automatically classified** under ADR 0002. [Window and lease handling](../../src/mail_import.py) · [UTC boundaries](../../src/mail_schedule.py)
