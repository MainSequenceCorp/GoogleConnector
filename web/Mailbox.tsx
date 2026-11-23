import { useState } from "react";
import { Button, Field, Input } from "@dev-mainsequence/command-center-sdk/controls";
import type { ConnectorRequest } from "./transport";

type Header = { message_id: string; subject: string; from: string };
type Review = { message: { subject: string; body_text: string }; fingerprint: string };
export function Mailbox({ transport }: { transport: ConnectorRequest }) {
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<Header[]>([]);
  const [selected, setSelected] = useState<{ id: string; review: Review }>();
  const [pending, setPending] = useState(false);
  const [status, setStatus] = useState("");
  async function request(path: string, data?: object) {
    const res = await transport("/api/connector/v1/mailbox/" + path, data
      ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) } : {});
    const result = await res.json().catch(() => null);
    if (!res.ok) throw new Error(typeof result?.detail === "string" ? result.detail : "Mailbox unavailable.");
    return result;
  }
  async function run(action: () => Promise<void>) {
    setPending(true); setStatus("");
    try { await action(); } catch (err) { setStatus(err instanceof Error ? err.message : "Mailbox unavailable."); }
    finally { setPending(false); }
  }
  return <section><h3>Share an email with CRM</h3>
    <Field label="Search messages from the last 30 days"><Input value={query} onChange={e => { setQuery(e.target.value); setItems([]); setSelected(undefined); }} /></Field>
    <Button disabled={pending || !query.trim()} onClick={() => void run(async () => {
      const now = new Date(); const page = await request("search/", { query, time_max: now.toISOString(),
        time_min: new Date(now.getTime() - 30 * 86400000).toISOString() });
      setItems(page.items); setSelected(undefined); if (!page.items.length) setStatus("No matching messages.");
    })}>Search mailbox</Button>
    {items.map(item => <div key={item.message_id}>{item.from} · {item.subject}
      <Button disabled={pending} onClick={() => void run(async () => setSelected({ id: item.message_id,
        review: await request("messages/" + encodeURIComponent(item.message_id) + "/") }))}>Review email</Button></div>)}
    {selected && <article><h4>{selected.review.message.subject}</h4><p>{selected.review.message.body_text}</p>
      <Button disabled={pending} onClick={() => void run(async () => {
        await request("selections/", { reference: crypto.randomUUID(), message_id: selected.id,
          fingerprint: selected.review.fingerprint, audience: "shared_crm_readers" });
        setSelected(undefined); setStatus("Email submitted. Choose its contact in CRM to save it to shared history.");
      })}>Submit this email for shared CRM history</Button></article>}
    {status && <p role="status">{status}</p>}
  </section>;
}
