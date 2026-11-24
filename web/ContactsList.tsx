import { useEffect, useState } from "react";
import { Button, Input } from "@dev-mainsequence/command-center-sdk/controls";
import { ActivityIndicator } from "@dev-mainsequence/command-center-sdk/feedback";
import { ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { FormField } from "./FormField";
import { DataTable } from "@dev-mainsequence/command-center-sdk/views";
import { SourceRows } from "./SourceRows";
import { googleRead } from "./google-read";
import type { GoogleBinding } from "./account-api";
import type { ConnectorRequest } from "./transport";

interface Contact {
  external_id: string;
  first_name?: string;
  last_name?: string;
  email?: string;
  phones?: string[];
  emails?: string[];
}
type PersonMatch = { uid: string; name: string; email?: string; phone?: string; archived: boolean };
type Matches = { matches_revision: string; matches: PersonMatch[] };
type AddResult = Matches | { uid: string; created: boolean };

interface ContactRow {
  candidate: Contact;
  claim_token: string;
}

function contactName({candidate:c}: ContactRow) {
  return [c.first_name, c.last_name].filter(Boolean).join(" ") || c.email || c.emails?.[0] || c.phones?.[0] || "Unnamed contact";
}

export function ContactsList({ transport, accountEmail, binding }: {
  transport: ConnectorRequest; accountEmail: string; binding: GoogleBinding;
}) {
  const [search, setSearch] = useState("");
  const [request, setRequest] = useState<{ token?: string }>({});
  const [rows, setRows] = useState<ContactRow[]>([]);
  const [next, setNext] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selected, setSelected] = useState<ContactRow>();
  const [canAdd, setCanAdd] = useState(false);
  const [saving, setSaving] = useState(false);
  const [matches, setMatches] = useState<Matches>();
  const [saved, setSaved] = useState<Record<string, string>>({});
  const [selectionError, setSelectionError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    async function read() {
      setLoading(true);
      setError("");
      try {
        const response = await transport("/api/connector/v1/directory-contacts/preview/", {
          method: "POST", signal: controller.signal, headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ binding, page_token: request.token }),
        });
        const data = await response.json().catch(() => null);
        if (!response.ok || !Array.isArray(data?.items)) {
          throw new Error(typeof data?.detail === "string" ? data.detail : "Google Contacts could not be loaded.");
        }
        if (controller.signal.aborted) return;
        setCanAdd(data.can_add_to_people === true);
        const items: ContactRow[] = data.items;
        setRows(previous => {
          if (!request.token) return items;
          const byId = new Map(previous.map(row => [row.candidate.external_id, row]));
          for (const item of items) byId.set(item.candidate.external_id, item);
          return Array.from(byId.values());
        });
        setNext(data.next_page_token);
      } catch (cause) {
        if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : "Google Contacts could not be loaded.");
      } finally {
        if (!controller.signal.aborted) setLoading(false);
      }
    }
    void read();
    return () => controller.abort();
  }, [transport, request, binding]);

  async function addPerson(row: ContactRow, choice?: { selected_uid?: string; matches_revision: string }) {
    setSaving(true);
    setSelectionError("");
    try {
      const result = await googleRead<AddResult>(transport, "directory-contacts/add/", {
        claim: row.claim_token, candidate: row.candidate, ...choice,
      });
      if ("matches" in result) { setSelected(row); setMatches(result); return; }
      setMatches(undefined);
      setSaved(previous => ({ ...previous, [row.candidate.external_id]: result.created ? "Added to People." : "Already in People." }));
    } catch (cause) {
      setMatches(undefined);
      setSelectionError(cause instanceof Error ? cause.message : "Could not add this person.");
    } finally {
      setSaving(false);
    }
  }
  const term = search.trim().toLocaleLowerCase();
  const visible = rows.filter(({ candidate: c }) =>
    [c.first_name, c.last_name, [c.first_name, c.last_name].filter(Boolean).join(" "), c.email, ...(c.emails ?? []), ...(c.phones ?? [])]
      .some(value => value?.toLocaleLowerCase().includes(term)));
  useEffect(() => {
    if (!error && !loading && term && next && !visible.length && next !== request.token) setRequest({ token: next });
  }, [error, loading, term, next, visible.length, request.token]);
  const busy = loading;
  if (selected) {
    const {candidate} = selected;
    const emails = candidate.emails?.length ? candidate.emails : candidate.email ? [candidate.email] : [];
    const status = saved[candidate.external_id];
    return <ApplicationPageStack as="section" aria-label="Contact details">
      <div><Button size="small" variant="ghost" disabled={saving} onClick={() => setSelected(undefined)}>Back to contacts</Button></div>
      <h3 className="workspace-copy">{contactName(selected)}</h3>
      <dl className="workspace-permissions">
        {emails.map(value => <div key={value}><dt>Email</dt><dd>{value}</dd></div>)}
        {candidate.phones?.map(value => <div key={value}><dt>Phone</dt><dd>{value}</dd></div>)}
      </dl>
      {matches && <section aria-label="Matching people"><h3>Possible matches in People</h3>
        <p>Choose the same person if they are listed here. Their Directory details will stay as they are.</p>
        <SourceRows rows={matches.matches} heading="Person" id={m => m.uid} label={m => m.name} action="Use"
          detail={m => [m.email, m.phone, m.archived ? "Archived" : null].filter(Boolean).join(" · ")}
          busy={saving} eligible={m => !m.archived}
          review={m => void addPerson(selected, {selected_uid:m.uid, matches_revision:matches.matches_revision})} />
        <Button size="small" variant="secondary" disabled={saving} onClick={() => void addPerson(selected, {matches_revision:matches.matches_revision})}>Add as a different person</Button>
      </section>}
      {canAdd && !matches && !status && <div><Button size="small" variant="primary" pending={saving} disabled={saving}
        onClick={() => void addPerson(selected)}>Add to People</Button></div>}
      {status && <p role="status">{status}</p>}
      {selectionError && <p role="alert">{selectionError}</p>}
    </ApplicationPageStack>;
  }
  return <ApplicationPageStack as="section" aria-label="Saved Google contacts">
    <h3 className="workspace-copy">Saved contacts</h3>
    <FormField label="Search contacts" help="Search saved contacts by name, email address or phone number.">
      <Input type="search" placeholder="e.g. Maya Chen" value={search} onChange={event => setSearch(event.target.value)} />
    </FormField>
    {loading && <ActivityIndicator label="Loading contacts…" size="small" />}
    {error && <p className="workspace-copy" role="alert">{error}</p>}

    {selectionError && <p role="alert">{selectionError}</p>}
    {!!visible.length && <DataTable items={visible} getId={row => row.candidate.external_id} presentation="auto" columns={[
      {id:"contact", header:"Contact", importance:"primary", renderCell: row => <div className="workspace-contact">
        <Button size="small" variant="ghost" disabled={saving} aria-label={"View " + contactName(row)}
          onClick={() => { setSelectionError(""); setMatches(undefined); setSelected(row); }}>{contactName(row)}</Button>
        {(row.candidate.first_name || row.candidate.last_name) && <small>{row.candidate.email || row.candidate.emails?.[0] || row.candidate.phones?.[0]}</small>}
      </div>},
      ...(canAdd ? [{id:"people", header:"People", importance:"secondary" as const, renderCell:(row: ContactRow) =>
        saved[row.candidate.external_id] ? <span role="status">{saved[row.candidate.external_id]}</span> :
        <Button size="small" disabled={saving || busy} aria-label={"Add " + contactName(row) + " to People"}
          onClick={() => void addPerson(row)}>Add to People</Button>}] : []),
    ]} />}
    {!loading && !error && !!rows.length && !visible.length && !next && <p role="status">No saved contacts match your search.</p>}
    {!loading && !error && !rows.length && !next && <p className="workspace-copy" role="status">
      No saved contacts found for {accountEmail || "this Google account"}. This list reads saved contacts with a name or email address. Google keeps automatically collected addresses under Other contacts.{" "}
      <a href="https://contacts.google.com/" target="_blank" rel="noopener noreferrer">Open Google Contacts</a>
    </p>}
    {!loading && !error && !rows.length && next && <p className="workspace-copy" role="status">More contacts are available on the next page.</p>}
    {!loading && <div className="workspace-account">
      {error ? <Button size="small" disabled={busy} onClick={() => setRequest({ ...request })}>Retry</Button>
        : next && <Button size="small" disabled={busy} onClick={() => setRequest({ token: next })}>Load more contacts</Button>}
      {!error && <Button size="small" variant="ghost" disabled={busy} onClick={() => setRequest({})}>Refresh contacts</Button>}
    </div>}
  </ApplicationPageStack>;
}
