import { useEffect, useState } from "react";
import { Button, Input } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { ResourcePicker } from "@dev-mainsequence/command-center-sdk/views";
import type { Prepare } from "./ManualReviews";
import { FormField } from "./FormField";
import { SourceRows } from "./SourceRows";
import type { GoogleBinding } from "./account-api";
import { googleRead, lastMonth } from "./google-read";
import type { ConnectorRequest } from "./transport";

type Source = "calendar" | "gmail";
type Candidate = { external_id: string; subject?: string; first_name?: string; last_name?: string; email?: string; scheduled_at?: string };
type Item = { candidate: Candidate; commit_claim_token?: string };
type Page = { items: Item[]; next_page_token?: string };
type Calendar = { id: string; summary: string; primary: boolean };
type Query = ReturnType<typeof lastMonth> & { binding: GoogleBinding; calendar_id?: string; gmail_query?: string; page_token?: string };
const primary = { value: "primary", label: "Primary calendar" };

function CalendarPicker({ transport, binding, value, change }: {
  transport: ConnectorRequest; binding: GoogleBinding; value: string; change: (id: string) => void;
}) {
  const [calendars, setCalendars] = useState<Calendar[]>([]);
  const [error, setError] = useState("");
  const [retry, reload] = useState(0);
  useEffect(() => {
    const ctl = new AbortController();
    async function read() {
      setError("");
      const all: Calendar[] = [];
      let token: string | undefined;
      do {
        const params = new URLSearchParams({ binding });
        if (token) params.set("page_token", token);
        const result = await googleRead<{ items: Calendar[]; next_page_token?: string }>(transport,
          "sources/calendar.events/calendars/?" + params, undefined, ctl.signal);
        all.push(...result.items);
        token = result.next_page_token;
      } while (token && !ctl.signal.aborted);
      if (!ctl.signal.aborted) setCalendars(all);
    }
    void read().catch(e => { if (!ctl.signal.aborted) setError(e.message); });
    return () => ctl.abort();
  }, [transport, binding, retry]);
  const options = [{...primary, label: calendars.find(c => c.primary && c.summary !== c.id)?.summary || primary.label},
    ...calendars.filter(c => !c.primary).map(c => ({ value: c.id, label: c.summary?.trim() && c.summary !== c.id ? c.summary : "Unnamed calendar" }))];
  return <><FormField label="Calendar" help="Choose the calendar whose recent events you want to review.">
    <ResourcePicker ariaLabel="Calendar" value={value} onValueChange={change} options={options} searchable={options.length > 6} fullWidth presentation="auto" />
  </FormField>{error && <div role="alert" className="workspace-account">{error}<Button size="small" onClick={() => reload(n => n+1)}>Retry calendars</Button></div>}</>;
}

export function SourceReview({ transport, binding, source, prepare, canListCalendars = true }: {
  transport: ConnectorRequest; binding: GoogleBinding; source: Source; prepare: Prepare; canListCalendars?: boolean;
}) {
  const calendar = source === "calendar";
  const [calendarId, setCalendarId] = useState("primary");
  const [search, setSearch] = useState("");
  const [query, setQuery] = useState<Query | undefined>(() => calendar ? { binding, calendar_id: "primary", ...lastMonth() } : undefined);
  const [rows, setRows] = useState<(Item & { query: Query })[]>([]);
  const [next, setNext] = useState<string>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [selectionError, setSelectionError] = useState("");
  const [pending, setPending] = useState("");
  const [revision, retry] = useState(0);
  useEffect(() => {
    if (!query) return;
    const ctl = new AbortController();
    setLoading(true); setError(""); setSelectionError("");
    if (!query.page_token) { setRows([]); setNext(undefined); }
    void googleRead<Page>(transport, "sources/" + (calendar ? "calendar.events" : "gmail.correspondents") + "/preview/", query, ctl.signal)
      .then(page => {
        if (ctl.signal.aborted) return;
        const items = page.items.map(row => ({ ...row, query }));
        setRows(old => [...new Map([...(query.page_token ? old : []), ...items].map(row => [row.candidate.external_id, row])).values()]);
        setNext(page.next_page_token);
      }).catch(e => { if (!ctl.signal.aborted) setError(e.message); })
      .finally(() => { if (!ctl.signal.aborted) setLoading(false); });
    return () => ctl.abort();
  }, [calendar, query, revision, transport]);
  function chooseCalendar(id: string) {
    setCalendarId(id); setSearch(""); setQuery({ binding, calendar_id: id, ...lastMonth() });
  }
  const label = ({candidate: c}: Item) => c.subject || [c.first_name, c.last_name].filter(Boolean).join(" ") || c.email || (calendar ? "Untitled event" : "Unnamed correspondent");
  const visible = calendar ? rows.filter(row => label(row).toLocaleLowerCase().includes(search.trim().toLocaleLowerCase())) : rows;
  return <ApplicationPageStack as="section">
    <h3 className="workspace-copy">{calendar ? "Calendar events" : "Gmail correspondents"}</h3>
    {calendar && canListCalendars && <CalendarPicker transport={transport} binding={binding} value={calendarId} change={chooseCalendar} />}
    {calendar && !canListCalendars && <p>Showing your primary calendar. Update Google access in Account to choose other calendars.</p>}
    <form className="workspace-search" onSubmit={e => {
      e.preventDefault(); if (!calendar && search.trim()) setQuery({ binding, gmail_query: search.trim(), ...lastMonth() });
    }}>
      <FormField label={calendar ? "Search events" : "Find correspondents"} help={calendar ? "Filter recent events by title." : "Search the last 30 days by sender, subject or keyword."}>
        <Input type="search" placeholder={calendar ? "e.g. Design review" : "e.g. from:robin@example.com"} value={search}
          onChange={e => setSearch(e.target.value)} />
      </FormField>
      {!calendar && <Button size="small" type="submit" disabled={!search.trim() || loading}>Search</Button>}
    </form>
    <small>Last 30 days</small>
    {loading && <p role="status">Loading {calendar ? "events" : "correspondents"}…</p>}
    {error && <div role="alert" className="workspace-account">{error}<Button size="small" onClick={() => retry(n => n+1)}>Retry</Button></div>}
    {selectionError && <p role="alert">{selectionError}</p>}
    {!!visible.length && <SourceRows rows={visible} heading={calendar ? "Event" : "Correspondent"} label={label}
      id={row => row.candidate.external_id} detail={({candidate:c}) => c.scheduled_at ? new Date(c.scheduled_at).toLocaleString() : c.email}
      pending={pending} busy={!!pending || loading} eligible={row => !!row.commit_claim_token} review={row => {
        setPending(row.candidate.external_id); setSelectionError("");
        void prepare({ claim: row.commit_claim_token, query: row.query }).catch(e => setSelectionError(e.message)).finally(() => setPending(""));
      }} />}
    {query && !loading && !error && !visible.length && <p role="status">{calendar ? "No matching events" : "No matching correspondents"}{next ? " on this page." : " in this period."}</p>}
    {query && next && !loading && !error && <div><Button size="small" onClick={() => setQuery({ ...query, page_token: next })}>{calendar ? "More events" : "More correspondents"}</Button></div>}
  </ApplicationPageStack>;
}
