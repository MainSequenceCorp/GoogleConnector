import { useEffect, useRef, useState, type ReactNode } from "react";
import { Button, Input } from "@dev-mainsequence/command-center-sdk/controls";
import {
  ApplicationCard,
  ApplicationPageStack,
} from "@dev-mainsequence/command-center-sdk/layout";
import { DataTable, ResourcePicker } from "@dev-mainsequence/command-center-sdk/views";
import { FormField } from "./FormField";
import type { ConnectorRequest } from "./transport";

export type Kind = "contact" | "correspondent" | "event" | "message";
export type Prepare = (input: object) => Promise<void>;
type Option = { uid: string; version: number; display_name: string };
type Review = {
  uid: string;
  kind: Kind;
  version: number;
  status: string;
  subject: string;
  fingerprint: string;
  source: { message_id?: string };
  issues: { path: string; question: string }[];
  matches: Option[];
  candidate?: {
    first_name?: string;
    last_name?: string;
    subject?: string;
    emails?: string[];
    scheduled_at?: string;
    organizer?: string;
  };
};
const base = "/api/connector/v1/record-import/";
const messages: Record<string, string> = {
  confirmed: "Saved in CRM.",
  created_after_review: "Created after review.",
  already_exists: "Already recorded in CRM.",
  dismissed: "Selection dismissed.",
};
async function request<T>(
  transport: ConnectorRequest,
  path: string,
  body?: object,
  signal?: AbortSignal,
): Promise<T> {
  const response = await transport(path, {
    method: body ? "POST" : "GET",
    signal,
    ...(body
      ? {
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
      : {}),
  });
  const data = await response.json();
  if (!response.ok)
    throw new Error(
      typeof data.detail === "string"
        ? data.detail
        : "The request could not be completed.",
    );
  return data;
}

export function ReviewCard({
  title,
  children,
}: {
  title: string;
  children: ReactNode;
}) {
  return (
    <ApplicationCard header={<h3>{title}</h3>}>
      <ApplicationPageStack>{children}</ApplicationPageStack>
    </ApplicationCard>
  );
}

function Picker({
  transport,
  path,
  resource,
  companyUid,
  label,
  help,
  selected,
  choose,
}: {
  transport: ConnectorRequest;
  path: string;
  resource: string;
  companyUid?: string;
  label: string;
  help: string;
  selected?: Option;
  choose: (value?: Option) => void;
}) {
  const [search, setSearch] = useState(""),
    [rows, setRows] = useState<Option[]>([]);
  const [error, setError] = useState(""),
    [loading, setLoading] = useState(false),
    [more, setMore] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError("");
    setRows([]);
    setMore(false);
    const timer = setTimeout(() => {
      request<{ items: Option[]; more: boolean }>(
        transport,
        path + "options/",
        { resource, search, company_uid: companyUid },
        controller.signal,
      )
        .then((data) => {
          if (!controller.signal.aborted) {
            setRows(data.items);
            setMore(data.more);
          }
        })
        .catch((err) => {
          if (!controller.signal.aborted) setError(err.message);
        })
        .finally(() => {
          if (!controller.signal.aborted) setLoading(false);
        });
    }, 150);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [transport, path, resource, search, companyUid]);
  const options =
    selected && !rows.some((o) => o.uid === selected.uid)
      ? [selected, ...rows]
      : rows;
  return (
    <FormField label={label} help={help}>
      <ResourcePicker
        fullWidth
        searchable
        ariaLabel={label}
        placeholder={`Search ${resource}`}
        searchValue={search}
        onSearchValueChange={setSearch}
        loading={loading}
        options={[
          { value: "", label: "None selected" },
          ...options.map((o) => ({ value: o.uid, label: o.display_name })),
        ]}
        value={selected?.uid ?? null}
        onValueChange={(uid) => choose(options.find((o) => o.uid === uid))}
      />
      {error && <p role="alert">{error}</p>}
      {more && <p>Narrow the search for more records.</p>}
    </FormField>
  );
}

function EditReview({
  row,
  transport,
  busy,
  save,
}: {
  row: Review;
  transport: ConnectorRequest;
  busy: boolean;
  save: (r: Review, body: object) => void;
}) {
  const path = base + row.kind + "/" + row.uid + "/";
  const email = row.kind === "message",
    event = row.kind === "event";
  const [mode, setMode] = useState<"create" | "link">(
    row.matches.length ? "link" : "create",
  );
  const [target, setTarget] = useState<Option>(),
    [participant, setParticipant] = useState<Option>();
  const [company, setCompany] = useState<Option>(),
    [deal, setDeal] = useState<Option>();
  const [first, setFirst] = useState(row.candidate?.first_name || ""),
    [last, setLast] = useState(row.candidate?.last_name || "");
  const [subject, setSubject] = useState(row.subject);
  const [body, setBody] = useState<string>(),
    [previewError, setPreviewError] = useState("");
  useEffect(() => {
    if (!email || !row.source.message_id || row.status === "applying") return;
    const controller = new AbortController();
    request<{ fingerprint: string; message: { body_text: string } }>(
      transport,
      "/api/connector/v1/mailbox/messages/" +
        encodeURIComponent(row.source.message_id) +
        "/",
      undefined,
      controller.signal,
    )
      .then((data) => {
        if (data.fingerprint !== row.fingerprint)
          throw new Error(
            "The email changed. Select the current message again.",
          );
        if (!controller.signal.aborted) setBody(data.message.body_text);
      })
      .catch((err) => {
        if (!controller.signal.aborted) setPreviewError(err.message);
      });
    return () => controller.abort();
  }, [email, transport, row.source.message_id, row.fingerprint, row.status]);
  const pick = (
    label: string,
    resource: string,
    help: string,
    selected: Option | undefined,
    choose: (v?: Option) => void,
  ) => (
    <Picker
      {...{ transport, path, resource, label, help, selected, choose }}
      companyUid={resource === "deals" ? company?.uid : undefined}
    />
  );
  const ref = (value?: Option) =>
    value && { uid: value.uid, version: value.version };
  const conflict = row.issues.some((i) => i.path === "conflict");
  if (row.status === "applying")
    return (
      <ReviewCard title={row.subject}>
        <p>The insert is awaiting confirmation.</p>
        <Button disabled={busy} onClick={() => save(row, { action: "retry" })}>
          Check and retry insert
        </Button>
      </ReviewCard>
    );
  return (
    <ReviewCard title={row.subject}>
      {row.issues.map((i) => (
        <p key={i.path}>{i.question}</p>
      ))}
      {!conflict && (
        <>
          {email ? (
            <>
              {previewError && <p role="alert">{previewError}</p>}
              {body !== undefined && (
                <p className="workspace-email-body">
                  {body || "No message text"}
                </p>
              )}
            </>
          ) : (
            <FormField
              label="CRM action"
              help="An existing record can be linked without changing its fields."
            >
              <select
                value={mode}
                onChange={(ev) => {
                  setMode(ev.target.value as typeof mode);
                  setTarget(undefined);
                }}
              >
                <option value="create">
                  Create {event ? "Interaction" : "Contact"}
                </option>
                <option value="link">
                  Link existing {event ? "Interaction" : "Contact"}
                </option>
              </select>
            </FormField>
          )}
          {(email || mode === "link") && (
            <>
              {mode === "link" &&
                row.matches.map((m) => (
                  <Button
                    key={m.uid}
                    variant="secondary"
                    onClick={() => setTarget(m)}
                  >
                    Select {m.display_name}
                  </Button>
                ))}
              {pick(
                event ? "Interaction" : "Contact",
                event ? "interactions" : "contacts",
                "Choose the CRM record that this source belongs to.",
                target,
                setTarget,
              )}
            </>
          )}
          {email && (
            <>
              {pick(
                "Company (optional)",
                "companies",
                "Associate this shared email with a company. CRM readers can see the published message.",
                company,
                (v) => {
                  setCompany(v);
                  setDeal(undefined);
                },
              )}
              {company &&
                pick(
                  "Deal (optional)",
                  "deals",
                  "Choose a deal for the selected company.",
                  deal,
                  setDeal,
                )}
            </>
          )}
          {mode === "create" &&
            !email &&
            (event ? (
              <>
                {row.candidate?.scheduled_at && (
                  <p>{new Date(row.candidate.scheduled_at).toLocaleString()}</p>
                )}
                <FormField
                  label="Meeting subject"
                  help="The subject appears on the CRM Interaction."
                >
                  <Input
                    value={subject}
                    placeholder="Quarterly rollout review"
                    onChange={(ev) => setSubject(ev.target.value)}
                  />
                </FormField>
                {row.candidate?.organizer && !participant && (
                  <p>
                    Meeting participant · {row.candidate.organizer} (organizer)
                  </p>
                )}
                {pick(
                  row.candidate?.organizer
                    ? "Use a different participant (optional)"
                    : "Participant",
                  "contacts",
                  "Choose a CRM Contact who attended the meeting.",
                  participant,
                  setParticipant,
                )}
              </>
            ) : (
              <>
                <FormField
                  label="First name"
                  help="Correct the given name before saving the Contact."
                >
                  <Input
                    placeholder="Robin"
                    value={first}
                    onChange={(ev) => setFirst(ev.target.value)}
                  />
                </FormField>
                <FormField
                  label="Last name"
                  help="Correct the family name before saving the Contact."
                >
                  <Input
                    placeholder="Meyer"
                    value={last}
                    onChange={(ev) => setLast(ev.target.value)}
                  />
                </FormField>
                {row.candidate?.emails?.map((x) => (
                  <p key={x}>{x}</p>
                ))}
              </>
            ))}
          <Button
            variant="primary"
            disabled={
              busy ||
              ((email || mode === "link") && !target) ||
              (email && body === undefined) ||
              (event &&
                mode === "create" &&
                (!subject.trim() ||
                  (!row.candidate?.organizer && !participant)))
            }
            onClick={() =>
              save(row, {
                action: email ? "create" : mode,
                target: ref(target),
                participant: ref(participant),
                first_name: first || null,
                last_name: last || null,
                subject: event ? subject : undefined,
                company: ref(company),
                deal: ref(deal),
                audience: email ? "shared_crm_readers" : undefined,
              })
            }
          >
            {email
              ? "Publish email to shared CRM readers"
              : mode === "link"
                ? "Link selected record"
                : event
                  ? "Create interaction"
                  : "Create contact"}
          </Button>
        </>
      )}
      <Button
        variant="secondary"
        disabled={busy}
        onClick={() => save(row, { action: "dismiss" })}
      >
        Dismiss selection
      </Button>
    </ReviewCard>
  );
}

export function ManualReviews({
  transport,
  kind,
  children,
}: {
  transport: ConnectorRequest;
  kind: Kind;
  children: (prepare: Prepare) => ReactNode;
}) {
  const [rows, setRows] = useState<Review[]>([]),
    [next, setNext] = useState<string>(),
    [revision, reload] = useState(0);
  const [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [message, setMessage] = useState("");
  const [listError, setListError] = useState(false);
  const [openedId, setOpenedId] = useState<string>();
  const opened = rows.find(row => row.uid === openedId);
  const reviewPanel = useRef<HTMLDivElement>(null);
  const reviewVersion = useRef(0);
  useEffect(() => {
    if (opened && !reviewPanel.current?.closest("[hidden]")) reviewPanel.current?.focus();
  }, [opened]);
  useEffect(() => {
    const ctl = new AbortController();
    const version = reviewVersion.current;
    setListError(false);
    request<{ items: Review[]; next?: string }>(
      transport,
      base + kind + "/",
      undefined,
      ctl.signal,
    )
      .then((data) => {
        if (!ctl.signal.aborted) {
          if (reviewVersion.current !== version) {
            reload(v => v + 1);
            return;
          }
          setRows(data.items);
          setNext(data.next);
        }
      })
      .catch(() => {
        if (!ctl.signal.aborted) setListError(true);
      });
    return () => ctl.abort();
  }, [kind, transport, revision]);
  const update = (row: Review) => {
    reviewVersion.current++;
    setRows((prev) => [
      ...(messages[row.status] ? [] : [row]),
      ...prev.filter((r) => r.uid !== row.uid),
    ]);
    setMessage(messages[row.status] || "");
    setError("");
  };
  const prepare: Prepare = async (input) => {
    const row = await request<Review>(transport, base + "selections/", { kind, ...input });
    update(row);
    setOpenedId(row.uid);
  };
  const save = async (row: Review, body: object) => {
    setBusy(true);
    setError("");
    try {
      update(
        await request<Review>(
          transport,
          base + kind + "/" + row.uid + "/resolve/",
          { version: row.version, ...body },
        ),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Review unavailable.");
      reload((v) => v + 1);
    } finally {
      setBusy(false);
    }
  };
  return (
    <ApplicationPageStack>
      <div hidden={!!opened}>{children(prepare)}</div>
      {message && <div ref={reviewPanel} tabIndex={-1} role="status">{message}</div>}
      {listError && <div role="alert" className="workspace-account">
        Could not load pending CRM reviews.
        <Button size="small" onClick={() => reload(v => v + 1)}>Retry pending reviews</Button>
      </div>}
      {error && <p role="alert">{error}</p>}
      {opened && <><div><Button size="small" variant="ghost" onClick={() => setOpenedId(undefined)}>Back to list</Button></div>
        <div key={opened.uid + ":" + opened.version} ref={reviewPanel} tabIndex={-1} role="region" aria-label={opened.subject}>
          <EditReview row={opened} {...{ busy, transport, save }} />
        </div>
      </>}
      {!opened && !!rows.length && <section aria-label="Pending CRM reviews">
        <h3 className="workspace-copy">Pending CRM reviews</h3>
        <DataTable items={rows} getId={row => row.uid} presentation="auto" columns={[
          { id: "review", header: "Review", importance: "primary", renderCell: row =>
            <Button size="small" variant="ghost" onClick={() => setOpenedId(row.uid)}>{row.subject}</Button> },
        ]} />
      </section>}
      {!opened && next && (
        <Button
          disabled={busy}
          onClick={async () => {
            try {
              const page = await request<{ items: Review[]; next?: string }>(
                transport,
                base + kind + "/?after=" + encodeURIComponent(next),
              );
              setRows((prev) => [
                ...prev,
                ...page.items.filter((r) => !prev.some((p) => p.uid === r.uid)),
              ]);
              setNext(page.next);
            } catch (err) {
              setError(
                err instanceof Error
                  ? err.message
                  : "Could not load selections.",
              );
            }
          }}
        >
          More selections
        </Button>
      )}
    </ApplicationPageStack>
  );
}
