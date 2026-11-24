import { useCallback, useEffect, useState } from "react";
import { Button, Input } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { importWorkflows, type ImportBinding } from "./account-api";
import { ResourcePicker } from "@dev-mainsequence/command-center-sdk/views";
import { SourceRows } from "./SourceRows";
import { ReviewCard } from "./ManualReviews";
import { FormField } from "./FormField";
import { MailJobSettings } from "./MailJobSettings";
import type { ConnectorRequest } from "./transport";

function fieldLabel(path: string) {
  const words = path
    .replace(/^\/?(?:source_facts|record)[/.]/, "")
    .split(/[/.]/)
    .filter(Boolean);
  return words
    .map((word) => (/^\d+$/.test(word) ? String(Number(word) + 1) : word.replaceAll("_", " ")))
    .join(" · ");
}

type Issue = { path: string; question: string; choices?: { value: string; label: string }[] };
type Review = {
  uid: string;
  version: number;
  subject: string;
  issues: Issue[];
  objects?: Record<string, { label: string; action: string | null }>;
  candidate?: { evidence: { path: string; part: string; quote: string }[] };
};
type Frequency = "off" | "daily";
type Enrollment = {
  enabled: boolean;
  processor: string;
  model_profile_uid: string | null;
  requires_model_consent: boolean;
  allow_pdf: boolean;
  frequency: Frequency;
  daily_time_utc?: string;
  scheduled_available?: boolean;
  schedule_revision: string | null;
  next_run_at: string | null;
};

function ExceptionForm({
  item,
  busy,
  submit,
}: {
  item: Review;
  busy: boolean;
  submit: (answers: Record<string, string>, dismiss: boolean) => void;
}) {
  const [answers, setAnswers] = useState<Record<string, string>>({});
  return (
    <ReviewCard title={item.subject || "Email review"}>
        {item.objects && (
          <ul>
            {Object.entries(item.objects).map(([key, obj]) => (
              <li key={key}>
                {key === "bill" ? "Vendor bill" : fieldLabel(key)} · {obj.label} ·{" "}
                {obj.action === "create"
                  ? "Ready to create"
                  : obj.action === "match"
                    ? "Matched"
                    : "Pending"}
              </li>
            ))}
          </ul>
        )}
        {item.candidate && (
          <details>
            <summary>Source evidence</summary>
            <ul>
              {item.candidate.evidence.map((e, i) => (
                <li key={i}>
                  {e.part} · {fieldLabel(e.path)} · “{e.quote}”
                </li>
              ))}
            </ul>
          </details>
        )}
        {item.issues.map((issue) => {
          const set = (value: string) =>
            setAnswers((previous) => ({ ...previous, [issue.path]: value }));
          return (
            <FormField
              key={issue.path}
              label={issue.question}
              help="Use the source document or verified ERP information. You can resolve one issue at a time."
            >
              {issue.choices?.length ? (
                <select
                  aria-label={issue.question}
                  value={answers[issue.path] || ""}
                  onChange={(e) => set(e.target.value)}
                >
                  <option value="">Choose a record</option>
                  {issue.choices.map((c) => (
                    <option key={c.value} value={c.value}>
                      {c.label}
                    </option>
                  ))}
                </select>
              ) : issue.path === "source" || issue.path === "bill.lines" ? (
                <textarea
                  rows={4}
                  aria-label={issue.question}
                  value={answers[issue.path] || ""}
                  placeholder={
                    issue.path === "source"
                      ? "Paste the relevant passage"
                      : '[{"description":"Service","quantity":"1","unit_price":"120.00"}]'
                  }
                  onChange={(e) => set(e.target.value)}
                />
              ) : (
                <Input
                  type={issue.path.endsWith("_date") ? "date" : "text"}
                  value={answers[issue.path] || ""}
                  placeholder={issue.path.endsWith("_date") ? undefined : "Enter the verified value"}
                  onChange={(e) => set(e.target.value)}
                />
              )}
            </FormField>
          );
        })}
        <div>
          <Button size="small"
            variant="primary"
            disabled={busy || !Object.values(answers).some((v) => v.trim())}
            onClick={() =>
              submit(Object.fromEntries(Object.entries(answers).filter(([, v]) => v.trim())), false)
            }
          >
            Submit resolution
          </Button>
          <Button size="small" variant="secondary" disabled={busy} onClick={() => submit({}, false)}>
            Recheck ERP records
          </Button>
          <Button size="small" variant="secondary" disabled={busy} onClick={() => submit({}, true)}>
            Dismiss
          </Button>
        </div>
    </ReviewCard>
  );
}

export function MailImport({
  transport,
  binding,
  canManageJob,
}: {
  transport: ConnectorRequest;
  binding: ImportBinding;
  canManageJob: boolean;
}) {
  const [stream, setStream] = useState<"inbox" | "sent">("inbox");
  const [choosingModel, setChoosingModel] = useState(false);
  if (choosingModel && canManageJob) return (
    <ApplicationPageStack>
      <div><Button size="small" variant="ghost" onClick={() => setChoosingModel(false)}>
        Back to {stream === "inbox" ? "Inbox" : "Sent"} import
      </Button></div>
      <MailJobSettings transport={transport} onSaved={() => setChoosingModel(false)} />
    </ApplicationPageStack>
  );
  return (
    <ApplicationPageStack>
      <FormField
        label="Mailbox stream"
        help="Each stream has its own enrollment, start date and reviews."
      >
        <ResourcePicker ariaLabel="Mailbox stream" value={stream} fullWidth presentation="auto"
          options={[{value: "inbox", label: "Inbox · " + importWorkflows[binding].inbox}, {value: "sent", label: "Sent · " + importWorkflows[binding].sent}]}
          onValueChange={value => setStream(value === "sent" ? "sent" : "inbox")} />
      </FormField>
      <StreamImport key={stream} transport={transport} binding={binding} stream={stream}
        onChooseModel={canManageJob ? () => setChoosingModel(true) : undefined} />
    </ApplicationPageStack>
  );
}

function StreamImport({
  transport,
  stream,
  binding,
  onChooseModel,
}: {
  transport: ConnectorRequest;
  binding: ImportBinding;
  stream: "inbox" | "sent";
  onChooseModel?: () => void;
}) {
  const purpose = importWorkflows[binding].purpose;
  const streamLabel = stream === "inbox" ? "Inbox" : "Sent";
  const [enrollment, setEnrollment] = useState<Enrollment>();
  const [openedId, setOpenedId] = useState<string>();
  const [reviewsLoaded, setReviewsLoaded] = useState(false);
  const [rows, setRows] = useState<Review[]>([]);
  const [activity, setActivity] = useState<
    { uid: string; status: string; label: string; record_uid: string | null }[]
  >([]);
  const [next, setNext] = useState<string | null>(null);
  const [start, setStart] = useState(() => new Date().toISOString().slice(0, 10));
  const [pdf, setPdf] = useState(false);
  const [frequency, setFrequency] = useState<Frequency>("daily");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const request = useCallback(
    async (path: string, method = "GET", body?: object) => {
      const res = await transport(
        "/api/connector/v1/mail-import/" +
          path +
          (path.includes("?") ? "&" : "?") +
          "stream=" +
          stream +
          "&binding=" +
          encodeURIComponent(binding),
        {
          method,
          ...(body
            ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
            : {}),
        },
      );
      const data = await res.json();
      if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Import unavailable");
      return data;
    },
    [transport, stream, binding],
  );
  const list = useCallback(
    async (cursor?: string) => {
      const latest = await request("activity/");
      setActivity(latest.items);
      const data = await request("reviews/" + (cursor ? "?after=" + encodeURIComponent(cursor) : ""));
      setRows((previous) => (cursor ? [...previous, ...data.items] : data.items));
      setNext(data.next);
      setReviewsLoaded(true);
    },
    [request],
  );
  const load = useCallback(async () => {
    const status = await request("enrollment/");
    setEnrollment(status);
    setPdf(status.allow_pdf);
    setFrequency(status.scheduled_available === false ? "off" : status.enabled ? status.frequency : "daily");
    if (status.enabled && !status.requires_model_consent) await list();
    else {
      setOpenedId(undefined);
      setReviewsLoaded(false);
      setRows([]);
      setActivity([]);
      setNext(null);
    }
  }, [request, list]);
  useEffect(() => {
    void load().catch((e) => setError(String(e.message)));
  }, [load]);
  async function run(fn: () => Promise<void>) {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Import unavailable");
    } finally {
      setBusy(false);
    }
  }
  const disableImport = enrollment?.enabled && (
    <Button size="small" variant="secondary" disabled={busy} onClick={() => void run(async () => {
      await request("enrollment/", "PUT", {
        enabled: false, start, allow_pdf: pdf, processor: enrollment.processor,
      });
      await load();
    })}>Disable import</Button>
  );
  const opened = rows.find(row => row.uid === openedId);
  if (opened) return <ApplicationPageStack>
    <div><Button size="small" variant="ghost" disabled={busy} onClick={() => setOpenedId(undefined)}>Back to pending reviews</Button></div>
    <ExceptionForm
      key={opened.uid + "-" + opened.version}
      item={opened}
      busy={busy}
      submit={(answers, dismiss) => void run(async () => {
        const result = await request("reviews/" + opened.uid + "/resolve/", "POST", {
          version: opened.version, answers, dismiss,
        });
        setMessage(result.status.replaceAll("_", " "));
        await list();
      })}
    />
    {error && <p role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
  </ApplicationPageStack>;
  return (
    <ApplicationPageStack>
      {!enrollment && !error && <p role="status">Loading import settings…</p>}
      {enrollment && !enrollment.processor && <>
        <p>Choose the model subscription you want to use to classify subjects and extract records from selected messages.</p>
        {onChooseModel ? (
          <div><Button size="small" variant="primary" onClick={onChooseModel}>Choose analysis model</Button></div>
        ) : <>
          <p>Choose your subscription in <strong>Email imports → Import settings</strong>.</p>
          <div><Button size="small" disabled={busy} onClick={() => void run(load)}>Check again</Button></div>
        </>}
        {disableImport}
      </>}
      {enrollment?.processor && (
        <FormField
          label="Automatic extraction"
          help="Choose when this mailbox stream is checked. You can also check it manually."
        >
          <ResourcePicker ariaLabel="Automatic extraction" value={frequency} disabled={busy} fullWidth presentation="auto"
            options={[{value: "off", label: "Off · manual checks only"}, ...(enrollment.scheduled_available === false ? [] : [{value: "daily", label: enrollment.daily_time_utc ? "Daily at " + enrollment.daily_time_utc + " UTC" : "Daily"}])]}
            onValueChange={value => setFrequency(value === "daily" ? "daily" : "off")} />
        </FormField>
      )}
      {enrollment?.scheduled_available === false && <p>Daily imports are unavailable until the mailbox worker has a verified extraction Agent in this Environment.</p>}
      {enrollment?.processor &&
        (enrollment.enabled && !enrollment.requires_model_consent ? (
          <>
            <p>Analysis model · {enrollment.processor}</p>
            {enrollment.next_run_at && (
              <p>
                Next scheduled check ·{" "}
                {new Date(enrollment.next_run_at).toLocaleString(undefined, { timeZone: "UTC" })}{" "}
                UTC
              </p>
            )}
            {frequency !== enrollment.frequency && (
              <Button size="small"
                variant="primary"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    await request("schedule/", "PUT", {
                      frequency,
                      expected_revision: enrollment.schedule_revision,
                    });
                    await load();
                    setMessage("Schedule saved.");
                  })
                }
              >
                Save schedule
              </Button>
            )}
            <div>
              <Button size="small"
                variant="primary"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    const page = await request("run/", "POST");
                    await load();
                    setMessage(
                      page.more
                        ? "Page processed. More messages are available."
                        : "Mailbox checked.",
                    );
                  })
                }
              >
                Check {streamLabel} now
              </Button>
              {disableImport}
            </div>
            {activity.length > 0 && (
              <details>
                <summary>Import results</summary>
                <ul>
                  {activity.map((item) => (
                    <li key={item.uid}>
                      {item.label} · {item.status.replaceAll("_", " ")}
                      {item.record_uid && <small> · {item.record_uid}</small>}
                    </li>
                  ))}
                </ul>
              </details>
            )}
            {reviewsLoaded && !rows.length && <p>No pending reviews for this stream.</p>}
            {!!rows.length && <section aria-label="Pending import reviews"><h3>Needs review</h3>
              <SourceRows rows={rows} heading="Email" id={r => r.uid} label={r => r.subject || "Untitled email"}
                detail={r => r.issues[0]?.question} review={r => setOpenedId(r.uid)} busy={busy} />
            </section>}
            {next && (
              <Button size="small" disabled={busy} onClick={() => void run(() => list(next))}>
                More reviews
              </Button>
            )}
          </>
        ) : (
          <>
            <p>
              With your approval, {enrollment.processor} will read subjects and selected message text
              from {stream === "inbox" ? "your inbox" : "your sent mail"}.{" "}
              {typeof purpose === "string" ? purpose : purpose[stream]} Main Sequence stores submitted content and responses in Agent history until deletion. Platform administrators can read that history.
            </p>
            {enrollment.requires_model_consent && <p>Extraction is paused until you accept this model. Your checkpoint and existing reviews are saved.</p>}
            {!enrollment.requires_model_consent && <FormField label="Import from" help="Choose the earliest message date to include.">
              <Input type="date" value={start} onChange={(e) => setStart(e.target.value)} />
            </FormField>}
            {!enrollment.requires_model_consent && (
              <label>
                <input type="checkbox" checked={pdf} onChange={(e) => setPdf(e.target.checked)} />{" "}
                Include selected PDF evidence
              </label>
            )}
            <Button size="small"
              variant="primary"
              disabled={busy || !start}
              onClick={() =>
                void run(async () => {
                  await request("enrollment/", "PUT", {
                    enabled: true,
                    frequency,
                    model_profile_uid: enrollment.model_profile_uid,
                    start,
                    allow_pdf: pdf,
                    processor: enrollment.processor,
                  });
                  await load();
                })
              }
            >
              {enrollment.requires_model_consent ? "Accept analysis model" : "Enable "+streamLabel+" import"}
            </Button>
            {enrollment.requires_model_consent && disableImport}
          </>
        ))}
      {error && <p role="alert">{error}</p>}
      {message && <p role="status">{message}</p>}
    </ApplicationPageStack>
  );
}
