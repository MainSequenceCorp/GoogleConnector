import { useState } from "react";
import { Button, Field, Input } from "@dev-mainsequence/command-center-sdk/controls";
import type { ConnectorRequest } from "./transport";
import type { GoogleBinding, GoogleSource } from "./account-api";

interface Item {
  candidate: { external_id: string; subject?: string; first_name?: string; last_name?: string; email?: string };
  claim_token: string;
  commit_claim_token?: string;
}
interface Page { items: Item[]; next_page_token?: string }

const paths = { contacts: "people.contacts", calendar: "calendar.events", gmail: "gmail.correspondents" };

export function SourceReview({ transport, binding, source }: { transport: ConnectorRequest; binding: GoogleBinding; source: GoogleSource }) {
  const [filter, setFilter] = useState(source === "calendar" ? "primary" : "");
  const [page, setPage] = useState<Page>();
  const [range, setRange] = useState<{ time_min: string; time_max: string }>();
  const [pending, setPending] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  async function post(path: string, body: object) {
    const response = await transport("/api/connector/v1/" + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const result = await response.json().catch(() => null);
    if (!response.ok || !result) throw new Error(typeof result?.detail === "string" ? result.detail : "The request could not be completed.");
    return result;
  }
  async function run(action: () => Promise<void>) {
    setPending(true); setError(""); setStatus("");
    try { await action(); } catch (cause) { setError(cause instanceof Error ? cause.message : "The request failed."); }
    finally { setPending(false); }
  }
  async function read(pageToken?: string) {
    const until = new Date();
    const period = pageToken && range ? range : { time_min: new Date(until.getTime() - 30 * 86400000).toISOString(), time_max: until.toISOString() };
    setRange(period);
    setPage(await post("sources/" + paths[source] + "/preview/", {
      binding, page_token: pageToken, ...(source === "calendar" ? { calendar_id: filter, ...period }
        : source === "gmail" ? { gmail_query: filter, ...period } : {}),
    }));
  }
  return <section>
    {source !== "contacts" && <Field label={source === "calendar" ? "Calendar ID · last 30 days" : "Gmail search · last 30 days"}>
      <Input value={filter} onChange={event => { setFilter(event.target.value); setPage(undefined); }} /></Field>}
    <Button disabled={pending || (source !== "contacts" && !filter.trim())} onClick={() => void run(() => read())}>Review available records</Button>
    {error && <p role="alert">{error}</p>}{status && <p role="status">{status}</p>}
    {page && !page.items.length && <p>No matching records.</p>}
    {page?.items.map(({ candidate, claim_token, commit_claim_token }) => <div key={candidate.external_id}>
      {candidate.subject || [candidate.first_name, candidate.last_name].filter(Boolean).join(" ") || candidate.email || candidate.external_id}
      <Button disabled={pending} onClick={() => void run(async () => {
        await post("selections/", { binding, reference: crypto.randomUUID(), review: claim_token, commit: commit_claim_token });
        setStatus("Selection submitted for CRM review.");
      })}>Submit to CRM for review</Button>
    </div>)}
    {page?.next_page_token && <Button disabled={pending} onClick={() => void run(() => read(page.next_page_token))}>Next records</Button>}
  </section>;
}
