import { useEffect, useRef, useState } from "react";
import { Button, Input } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { FormField } from "./FormField";
import { SourceRows } from "./SourceRows";
import { googleRead, lastMonth } from "./google-read";
import type { Prepare } from "./ManualReviews";
import type { ConnectorRequest } from "./transport";

type Header = { message_id: string; subject: string; from: string; date?: string };
type Query = ReturnType<typeof lastMonth> & { query: string; page_token?: string };
const recent = "newer_than:30d";

export function Mailbox({ transport, prepare }: { transport: ConnectorRequest; prepare: Prepare }) {
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState<Query>(() => ({ query: recent, ...lastMonth() }));
  const [items, setItems] = useState<Header[]>([]);
  const [next, setNext] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const [reviewError, setReviewError] = useState("");
  const [revision, retry] = useState(0);
  useEffect(() => {
    const ctl = new AbortController();
    setLoading(true); setError(""); setReviewError("");
    if (!query.page_token) { setItems([]); setNext(undefined); }
    void googleRead<{ items: Header[]; next_page_token?: string }>(transport, "mailbox/search/", query, ctl.signal)
      .then(page => {
        if (ctl.signal.aborted) return;
        setItems(old => [...new Map([...(query.page_token ? old : []), ...page.items].map(row => [row.message_id, row])).values()]);
        setNext(page.next_page_token);
      }).catch(e => { if (!ctl.signal.aborted) setError(e.message); })
      .finally(() => { if (!ctl.signal.aborted) setLoading(false); });
    return () => ctl.abort();
  }, [query, transport, revision]);
  const selectedMessage = useRef<AbortController>(undefined);
  useEffect(() => () => selectedMessage.current?.abort(), []);
  async function review(row: Header) {
    selectedMessage.current?.abort();
    const ctl = new AbortController();
    selectedMessage.current = ctl;
    setPending(row.message_id); setReviewError("");
    try {
      const msg = await googleRead<{ fingerprint: string }>(transport, "mailbox/messages/" + encodeURIComponent(row.message_id) + "/", undefined, ctl.signal);
      if (ctl.signal.aborted) return;
      await prepare({ message_id: row.message_id, fingerprint: msg.fingerprint });
    } catch (cause) { if (!ctl.signal.aborted) setReviewError(cause instanceof Error ? cause.message : "Could not open this message."); }
    finally { if (!ctl.signal.aborted) setPending(""); }
  }
  return <ApplicationPageStack as="section" aria-label="Gmail messages">
    <h3 className="workspace-copy">Messages</h3>
    <form className="workspace-search" onSubmit={e => { e.preventDefault(); setQuery({ query: search.trim() || recent, ...lastMonth() }); }}>
      <FormField label="Search messages" help="Search the last 30 days by sender, subject or keyword.">
        <Input type="search" value={search} placeholder="e.g. subject:invoice" onChange={e => setSearch(e.target.value)} />
      </FormField><Button type="submit" size="small" disabled={loading}>Search</Button>
    </form>
    <small>Last 30 days</small>
    {loading && <p role="status">Loading messages…</p>}
    {error && <div role="alert" className="workspace-account">{error}<Button size="small" onClick={() => retry(n => n+1)}>Retry</Button></div>}
    {reviewError && <p role="alert">{reviewError}</p>}
    {!loading && !error && !items.length && <p role="status">No matching messages in this period.</p>}
    {!!items.length && <SourceRows rows={items} heading="Message" id={row => row.message_id} label={row => row.subject || "Untitled email"}
      detail={row => [row.from, row.date && !isNaN(Date.parse(row.date)) ? new Date(row.date).toLocaleDateString() : undefined].filter(Boolean).join(" · ")}
      pending={pending} busy={!!pending || loading} review={row => void review(row)} />}
    {next && !loading && !error && <div><Button size="small" onClick={() => setQuery({ ...query, page_token: next })}>More messages</Button></div>}
  </ApplicationPageStack>;
}
