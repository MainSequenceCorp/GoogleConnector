import { EmailImports } from "./EmailImports";
import { Mailbox } from "./Mailbox";
import { ManualReviews } from "./ManualReviews";
import { SourceReview } from "./SourceReview";
import { ContactsList } from "./ContactsList";
import { useEffect, useMemo, useRef, useState } from "react";
import { Badge, Button } from "@dev-mainsequence/command-center-sdk/controls";
import { ActivityIndicator, ApplicationStatusScreen } from "@dev-mainsequence/command-center-sdk/feedback";
import {
  ApplicationCard, ApplicationPageStack,
} from "@dev-mainsequence/command-center-sdk/layout";
import type { StaticSiteIframeClient } from "@dev-mainsequence/command-center-sdk/embed";
import { MailCatalogClient } from "./MailCatalog";
import { requestFrom, type ConnectorRequest } from "./transport";
import { GOOGLE_PEOPLE_BINDING, GOOGLE_CALENDAR_BINDING, GOOGLE_CONTACTS_BINDING, GOOGLE_GMAIL_BINDING, isImportBinding, type GoogleBinding } from "./account-api";
import { ResourceDetailShell } from "@dev-mainsequence/command-center-sdk/views";
import { resolveResourceDetailTabs } from "@dev-mainsequence/command-center-sdk/resource";
import { useGoogleWorkspaceConnection } from "./useConnection";
import "./configuration.css";

type GoogleAccount = ReturnType<typeof useGoogleWorkspaceConnection>;

function connectionStatus(account: GoogleAccount) {
  if (account.connected) return { label: "Connected", variant: "success" } as const;
  if (account.closing) return { label: "Disconnect pending", variant: "warning" } as const;
  if (account.error) return { label: "Connection unavailable", variant: "danger" } as const;
  return { label: "Disconnected", variant: "neutral" } as const;
}

export function GoogleAuthorizationFeedback({ account }: { account: GoogleAccount }) {
  const authorizeLink = useRef<HTMLAnchorElement>(null);
  const authorizationUrl = account.attempt?.needsLink ? account.attempt.url : undefined;
  useEffect(() => {
    if (authorizationUrl) authorizeLink.current?.focus();
  }, [authorizationUrl]);
  if (!account.error && !account.attempt) return null;
  return <>
    {account.error ? <p className="workspace-copy" role="alert">{account.error}</p> : null}
    {authorizationUrl ? <p className="workspace-copy" role="status">
      <a ref={authorizeLink} href={authorizationUrl} target="_blank" rel="noopener noreferrer">Authorize Google in a new tab</a>. Return here after authorizing.
    </p> : account.attempt && <p className="workspace-copy" role="status">Waiting for approval in the Google tab…</p>}
  </>;
}

function GoogleConnectionPanel({ account, bindings }: { account: GoogleAccount; bindings: GoogleBinding[] }) {
  const [confirm, setConfirm] = useState(false);
  const permissions = [
    ["contacts", "Saved contacts"], ["calendar_list", "Calendar list"], ["calendar_events", "Calendar events"], ["gmail", "Gmail messages"],
  ] as const;
  const missing = account.connection?.missing_permissions ?? [];
  const busy = !!account.pending || !!account.attempt;
  return <ApplicationPageStack as="section" aria-label="Google account access">
    {account.connected ? <>
      <h3 className="workspace-copy">Account access</h3>
      <dl className="workspace-permissions">
        {permissions.map(([id, label]) => <div key={id}><dt>{label}</dt><dd>{missing.includes(id) ? "Approval needed" : "Read-only"}</dd></div>)}
      </dl>
      <p className="workspace-copy">ERP can read the sources you approve. It cannot send email or edit your Google records.</p>
    </> : !account.closing && <><h2 className="workspace-copy">Connect your Google account</h2>
      <p className="workspace-copy">Give ERP read-only access to saved contacts, calendars, events and Gmail messages in one Google approval.</p></>}
    {account.connection?.revocation_status === "failed" && <p role="status">ERP access was closed. Google could not confirm revocation.</p>}
    {!account.closing && (!account.connected || missing.length > 0) && <div>
      <Button size="small" variant="primary" pending={account.pending === "connect"} disabled={busy || !bindings.length}
        onClick={() => void account.connect()}>{account.connected ? "Update Google access" : "Connect Google account"}</Button>
    </div>}
    {(account.connected || account.closing) && <div className="workspace-stack">
      {confirm && <p className="workspace-copy">Disconnect this account and stop future Google reads?</p>}
      <div className="workspace-account">
        <Button size="small" variant="danger" pending={account.pending === "disconnect"} disabled={busy}
          onClick={() => confirm || account.closing ? void account.disconnect() : setConfirm(true)}>
          {account.closing ? "Retry disconnect" : "Disconnect account"}
        </Button>
        {confirm && <Button size="small" variant="ghost" disabled={busy} onClick={() => setConfirm(false)}>Cancel</Button>}
      </div>
    </div>}
    <GoogleAuthorizationFeedback account={account} />
  </ApplicationPageStack>;
}

export function Configuration({ client }: { client: StaticSiteIframeClient }) {
  const transport = useMemo(() => requestFrom(client), [client]);
  const [settings, setSettings] = useState<{ bindings: GoogleBinding[]; setup_required?: string; can_manage_mail_job?: boolean }>();
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    transport("/api/connector/v1/configuration/", { signal: controller.signal })
      .then(async response => {
        const data = await response.json();
        if (!response.ok) throw new Error(typeof data?.detail === "string" ? data.detail : "Could not load available permissions.");
        if (!controller.signal.aborted) { setSettings(data); setError(""); }
      }).catch(cause => {
        if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : "Could not load available permissions.");
      });
    return () => controller.abort();
  }, [transport, reload]);
  return !settings && !error
      ? <ApplicationStatusScreen variant="contained" titleAs="h2" title="Loading configuration" />
      : settings?.setup_required
        ? <ApplicationCard header={<h2>Setup required</h2>}>
            <p className="workspace-copy" role="status">{settings.setup_required}</p>
          </ApplicationCard>
        : <MailCatalogClient.Provider value={import.meta.env.DEV && window.parent === window.top ? null : client}><WorkspaceConfiguration canManageJob={settings?.can_manage_mail_job === true} transport={transport} bindings={settings?.bindings ?? []} error={error}
            retry={() => { setError(""); setReload(value => value + 1); }} /></MailCatalogClient.Provider>;
}

function WorkspaceConfiguration({ transport, bindings, error, retry, canManageJob }: {
  transport: ConnectorRequest; bindings: GoogleBinding[]; error: string; retry: () => void; canManageJob: boolean;
}) {
  const account = useGoogleWorkspaceConnection(transport);
  if (account.loading) return <ActivityIndicator label="Checking Google account" size="small" />;
  return <ApplicationPageStack as="section" aria-label="Google Workspace connection">
    {error && <ApplicationStatusScreen variant="contained" state="error" titleAs="h2"
      title="Configuration unavailable" message={error} action={{ label: "Retry", onSelect: retry }} />}
    <WorkspaceTabs key={[account.connection?.uid, account.connection?.generation, account.connection?.status, account.connection?.granted_sources.join(",")].join(":")}
      account={account} transport={transport} bindings={bindings} canManageJob={canManageJob} />
  </ApplicationPageStack>;
}

const sections = [
  { id: "account", label: "Account" }, { id: "contacts", label: "Contacts" },
  { id: "calendar", label: "Calendar" }, { id: "gmail", label: "Gmail" }, { id: "imports", label: "Email imports" },
] as const;

function WorkspaceTabs({ account, transport, bindings, canManageJob }: {
  account: GoogleAccount; transport: ConnectorRequest; bindings: GoogleBinding[]; canManageJob: boolean;
}) {
  const imports = bindings.filter(isImportBinding);
  const connection = account.connection;
  const granted = (source: "contacts" | "calendar" | "gmail") => account.connected && connection?.granted_sources.includes(source);
  const contactsBinding = bindings.includes(GOOGLE_PEOPLE_BINDING) ? GOOGLE_PEOPLE_BINDING : GOOGLE_CONTACTS_BINDING;
  const visible = {
    account: true,
    contacts: account.connected && bindings.includes(contactsBinding),
    calendar: account.connected && bindings.includes(GOOGLE_CALENDAR_BINDING),
    gmail: account.connected && bindings.includes(GOOGLE_GMAIL_BINDING),
    imports: canManageJob || (account.connected && imports.length > 0),
  };
  const [selected, setSelected] = useState("account");
  const [visited, setVisited] = useState<string[]>(["account"]);
  const [gmailPeople, setGmailPeople] = useState(false);
  const [openedPeople, setOpenedPeople] = useState(false);
  const { tabs, activeTab } = resolveResourceDetailTabs(sections.map(section => ({ ...section, isVisible: () => visible[section.id] })),
    { activeTabId: selected, resource: visible });
  function open(id: string) {
    setSelected(id); setVisited(previous => previous.includes(id) ? previous : [...previous, id]);
  }
  const status = connectionStatus(account);
  const accountPanel = <GoogleConnectionPanel account={account} bindings={bindings} />;
  function content(id: string) {
    if (id === "account") return accountPanel;
    if (id === "imports") return <EmailImports transport={transport} bindings={imports} account={connection} canManageJob={canManageJob} openAccount={() => open("account")} />;
    if (!granted(id as "contacts" | "calendar" | "gmail")) return <ApplicationPageStack>
      <p className="workspace-copy">Google approval is needed to read {id === "gmail" ? "Gmail messages" : id === "calendar" ? "calendar events" : "saved contacts"}.</p>
      <div><Button size="small" onClick={() => open("account")}>View account access</Button></div>
    </ApplicationPageStack>;
    if (id === "contacts") return <ContactsList transport={transport} binding={contactsBinding} accountEmail={connection!.display_email} />;
    if (id === "calendar") return <ManualReviews transport={transport} kind="event">
      {prepare => <SourceReview transport={transport} binding={GOOGLE_CALENDAR_BINDING} source="calendar" prepare={prepare}
        canListCalendars={!connection?.missing_permissions.includes("calendar_list")} />}
    </ManualReviews>;
    return <ApplicationPageStack>
      <div className="workspace-account"><Button variant="ghost" size="small" onClick={() => {
        setGmailPeople(!gmailPeople); setOpenedPeople(true);
      }}>{gmailPeople ? "Back to messages" : "Find correspondents"}</Button></div>
      <div hidden={gmailPeople}><ManualReviews transport={transport} kind="message">
        {prepare => <Mailbox transport={transport} prepare={prepare} />}
      </ManualReviews></div>
      {openedPeople && <div hidden={!gmailPeople}><ManualReviews transport={transport} kind="correspondent">
        {prepare => <SourceReview transport={transport} binding={GOOGLE_GMAIL_BINDING} source="gmail" prepare={prepare} />}
      </ManualReviews></div>}
    </ApplicationPageStack>;
  }
  return <ResourceDetailShell embedded tabsLabel="Google Workspace sections" tabs={tabs.length > 1 ? tabs : []}
    activeTabId={activeTab?.id} onTabChange={open}
    summary={<div className="workspace-account" role="status">
      {connection?.display_email && <strong>{connection.display_email}</strong>}<Badge variant={status.variant}>{status.label}</Badge>
      {account.connected && <span>Read-only access</span>}
    </div>}>
    {tabs.map(section => (visited.includes(section.id) || section.id === activeTab?.id) &&
      <div key={section.id} hidden={section.id !== activeTab?.id}>{content(section.id)}</div>)}
  </ResourceDetailShell>;
}
