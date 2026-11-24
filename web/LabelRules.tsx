import { useEffect, useState } from "react";
import { Button } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { ResourcePicker } from "@dev-mainsequence/command-center-sdk/views";
import { FormField } from "./FormField";
import type { GoogleConnection } from "./account-api";
import type { ConnectorRequest } from "./transport";

type Stream = "inbox" | "sent";
type Rule = { label_id: string; mode: "suggest" | "direct"; class_keys: string[] };
type Draft = Rule & { rowId: string };
type Saved = { revision: string; rules: Rule[] };
type Options = {
  revision: string; connection_uid: string; generation: number;
  labels: { id: string; display_name: string }[];
  concepts: { class_key: string; display_name: string; destination: string }[];
};

function draft(rules: Rule[]): Draft[] {
  return rules.map(rule => ({ ...rule, rowId: crypto.randomUUID() }));
}

function RuleEditor({ transport, stream, account }: {
  transport: ConnectorRequest; stream: Stream; account: GoogleConnection;
}) {
  const [saved, setSaved] = useState<Saved>();
  const [options, setOptions] = useState<Options>();
  const [rows, setRows] = useState<Draft[]>([]);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [reload, setReload] = useState(0);
  const base = "/api/connector/v1/mail-import/label-rules/";
  const query = "?stream=" + stream;

  useEffect(() => {
    const ctl = new AbortController();
    async function read(path: string) {
      const response = await transport(base + path + query, { signal: ctl.signal });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not load label rules.");
      return data;
    }
    setLoading(true);
    Promise.all([read(""), read("options/")]).then(([book, choices]: [Saved, Options]) => {
      if (ctl.signal.aborted) return;
      if (book.revision !== choices.revision || choices.connection_uid !== account.uid || choices.generation !== account.generation)
        throw new Error("The mailbox settings changed. Reload the current configuration.");
      setOptions(choices);
      setSaved(book);
      setRows(draft(book.rules));
      setConflict(false);
      setError("");
      setMessage("");
    }).catch(cause => {
      if (!ctl.signal.aborted) setError(cause.message);
    }).finally(() => {
      if (!ctl.signal.aborted) setLoading(false);
    });
    return () => ctl.abort();
  }, [transport, query, reload, account.uid, account.generation]);

  function update(row: Draft, patch: Partial<Rule>) {
    setMessage("");
    setRows(current => current.map(r => r.rowId === row.rowId ? { ...r, ...patch } : r));
  }

  const rules = rows.map(({ label_id, mode, class_keys }) => ({ label_id, mode, class_keys }));
  const dirty = !!saved && JSON.stringify(rules) !== JSON.stringify(saved.rules);
  const invalid = rules.some(r => !r.label_id || !r.class_keys.length || (r.mode === "direct" && r.class_keys.length !== 1));

  async function save() {
    if (!saved || saving) return;
    setSaving(true);
    setMessage("");
    setError("");
    try {
      const response = await transport(base + query, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ expected_revision: saved.revision, rules }),
      });
      const data = await response.json();
      if (!response.ok) {
        if (response.status === 409) setConflict(true);
        const issue = data.detail;
        const field = typeof issue?.field === "string" && /^rules\.(\d+)\./.exec(issue.field);
        throw new Error((field ? "Rule " + (Number(field[1]) + 1) + ". " : "") +
          (typeof issue === "string" ? issue : issue?.message ?? "Could not save label rules."));
      }
      setSaved(data);
      setRows(draft(data.rules));
      setMessage("Label rules saved.");
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Could not save label rules.");
    } finally { setSaving(false); }
  }

  return <ApplicationPageStack>
    {stream === "inbox" && <p className="workspace-copy">Archived messages are outside Inbox imports.</p>}
    {error && <p role="alert">{error}</p>}
    {message && <p role="status">{message}</p>}
    {loading && <p role="status">Loading label rules…</p>}
    {options && saved && <>
      {!rows.length && <p className="workspace-copy">Messages are classified from their subjects. Add a rule to use a Gmail label.</p>}
      {rows.map((row, index) => {
        const labels = options.labels.map(l => ({ value: l.id, label: l.display_name,
          disabled: rows.some(r => r.rowId !== row.rowId && r.label_id === l.id) }));
        if (row.label_id && !labels.some(l => l.value === row.label_id))
          labels.push({ value: row.label_id, label: "Label unavailable", disabled: true });
        const concepts = options.concepts.map(c => ({ value: c.class_key, label: c.display_name, subtitle: c.destination }));
        for (const key of row.class_keys) {
          if (!concepts.some(c => c.value === key))
            concepts.push({ value: key, label: "Concept unavailable", subtitle: "" });
        }
        const picker = { searchable: true, fullWidth: true, options: concepts, ariaLabel: "ERP concepts",
          placeholder: "Choose ERP concepts", disabled: saving || loading };
        return <fieldset key={row.rowId} className="label-rule" disabled={saving || loading}>
          <legend>Rule {index + 1}</legend>
          <FormField label="Gmail label" help="Choose a user-created label from this Google account." required>
            <ResourcePicker ariaLabel="Gmail label" searchable fullWidth options={labels}
              placeholder="Choose a Gmail label" emptyMessage="No matching Gmail labels"
              value={row.label_id || null} onValueChange={label_id => update(row, { label_id })} />
          </FormField>
          <FormField label="Action" required help="Suggest concepts to the subject classifier, or use the label to select one extractor directly.">
            <select aria-label="Action" value={row.mode}
              onChange={e => update(row, { mode: e.target.value as Rule["mode"] })}>
              <option value="suggest">Suggest concepts</option><option value="direct">Route directly</option>
            </select>
          </FormField>
          <FormField label="ERP concepts" required help={row.mode === "direct" ? "Choose one concept for direct extraction." : "The subject classifier can choose any eligible concept."}>
            {row.mode === "direct" ? <ResourcePicker {...picker} value={row.class_keys.length === 1 ? row.class_keys[0] : null}
              onValueChange={key => update(row, { class_keys: [key] })} /> :
              <ResourcePicker {...picker} mode="multiple" value={row.class_keys}
                renderValue={selected => selected.map(option => option.label).join(", ") || "Choose ERP concepts"}
                onValueChange={keys => update(row, { class_keys: [...keys] })} />}
          </FormField>
          <Button variant="ghost" onClick={() => { setMessage(""); setRows(current => current.filter(r => r.rowId !== row.rowId)); }}>Remove rule</Button>
          {row.mode === "direct" && <p className="label-rule__notice">Matching messages can be opened for this concept even when the subject is vague.</p>}
        </fieldset>;
      })}
      <div className="workspace-account">
        <Button disabled={saving || loading} onClick={() => { setMessage(""); setRows(current => [...current, ...draft([{ label_id: "", mode: "suggest", class_keys: [] }])]); }}>Add rule</Button>
        <Button variant="primary" disabled={!dirty || invalid || loading || conflict || saving} pending={saving} onClick={() => void save()}>Save rules</Button>
        {dirty && <Button variant="ghost" disabled={saving || loading} onClick={() => { setRows(draft(saved.rules)); setError(""); setMessage(""); }}>Cancel</Button>}
      </div>
    </>}
    {!loading && <Button variant="ghost" disabled={saving} onClick={() => setReload(n => n + 1)}>
      {dirty ? "Discard edits and reload" : "Reload rules"}
    </Button>}
  </ApplicationPageStack>;
}

export function LabelRules({ transport, account }: { transport: ConnectorRequest; account: GoogleConnection }) {
  const [stream, setStream] = useState<Stream>("inbox");
  return <ApplicationPageStack>
    <h3 className="workspace-copy">Gmail label rules</h3>
    <FormField label="Mail stream" help="Inbox and Sent have separate label rules.">
      <select aria-label="Mail stream" value={stream} onChange={e => setStream(e.target.value as Stream)}>
        <option value="inbox">Inbox</option><option value="sent">Sent</option>
      </select>
    </FormField>
    <RuleEditor key={stream} stream={stream} transport={transport} account={account} />
  </ApplicationPageStack>;
}
