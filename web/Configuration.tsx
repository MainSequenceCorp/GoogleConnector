import { Mailbox } from "./Mailbox";
import { SourceReview } from "./SourceReview";
import { useEffect, useMemo, useRef, useState } from "react";
import { Button } from "@dev-mainsequence/command-center-sdk/controls";
import { ActivityIndicator } from "@dev-mainsequence/command-center-sdk/feedback";
import { ApplicationCard, ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import type { StaticSiteIframeClient } from "@dev-mainsequence/command-center-sdk/embed";
import { requestFrom, type ConnectorRequest } from "./transport";
import { GOOGLE_ACCOUNT_BINDING, googleBindingSources, type GoogleBinding } from "./account-api";
import { useGoogleWorkspaceConnection } from "./useConnection";

type GoogleAccount = ReturnType<typeof useGoogleWorkspaceConnection>;

function connectionLabel(account: GoogleAccount) {
  if (account.connected) return `Connected as ${account.connection?.display_email}`;
  if (account.closing) return "Disconnect pending";
  return account.error ? "Connection unavailable" : "Disconnected";
}

export function GoogleAuthorizationFeedback({ account }: { account: GoogleAccount }) {
  const authorizeLink = useRef<HTMLAnchorElement>(null);
  const authorizationUrl = account.attempt?.url;
  useEffect(() => {
    if (authorizationUrl) authorizeLink.current?.focus();
  }, [authorizationUrl]);
  if (!account.error && !account.attempt) return null;
  return <ApplicationCard>
    {account.error ? <p role="alert">{account.error}</p> : null}
    {authorizationUrl ? <p role="status">
      <a ref={authorizeLink} href={authorizationUrl} target="_blank" rel="noopener noreferrer">Authorize Google in a new tab</a>. Return here after authorizing.
    </p> : null}
  </ApplicationCard>;
}

function GoogleConnectionPanel({ account, canConnect }: { account: GoogleAccount; canConnect: boolean }) {
  return <>
    <GoogleAuthorizationFeedback account={account} />
    <ApplicationCard header={<h2>Google account</h2>}>
      {account.loading ? <ActivityIndicator label="Checking Google account" size="small" /> : <>
        <p role="status">{connectionLabel(account)}</p>
        {account.connection?.revocation_status === "failed" ? <p>CRM access was closed. Google could not confirm revocation.</p> : null}
        {account.connected || account.closing
          ? <Button pending={account.pending === "disconnect"} disabled={!!account.attempt || (!!account.pending && account.pending !== "disconnect")}
              onClick={() => void account.disconnect()}>{account.closing ? "Retry disconnect" : "Disconnect Google Workspace"}</Button>
          : <Button disabled={!canConnect || !!account.pending || !!account.attempt} onClick={() => void account.connect(GOOGLE_ACCOUNT_BINDING)}>Connect Google Workspace</Button>}
      </>}
    </ApplicationCard>
  </>;
}


function SetupGuide() {
  return <details>
    <summary>Setup guide</summary>
    <ol>
      <li>Select Connect Google Workspace, authorize your account in the new tab, then return here.</li>
      <li>Grant access to the features you need. Review available records and submit your selections.</li>
      <li>Open CRM → Submitted records to review the proposed changes.</li>
    </ol>
    <p>Use Disconnect Google Workspace to end this account's consent. If the connection is closing, use Retry disconnect.</p>
  </details>;
}

export function Configuration({ client }: { client: StaticSiteIframeClient }) {
  const transport = useMemo(() => requestFrom(client), [client]);
  const [settings, setSettings] = useState<{ bindings: GoogleBinding[]; setup_required?: string }>();
  const [error, setError] = useState("");
  useEffect(() => {
    const controller = new AbortController();
    transport("/api/connector/v1/configuration/", { signal: controller.signal })
      .then(async response => {
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail ?? "Could not load available permissions.");
        if (!controller.signal.aborted) setSettings(data);
      }).catch(cause => { if (!controller.signal.aborted) setError(String(cause.message)); });
    return () => controller.abort();
  }, [transport]);
  if (settings?.setup_required) return <ApplicationCard header={<h2>Google Workspace setup</h2>}>
    <p role="status">{settings.setup_required}</p><SetupGuide />
  </ApplicationCard>;
  if (!settings && !error) return <ActivityIndicator label="Loading configuration" size="small" />;
  return <WorkspaceConfiguration transport={transport} bindings={settings?.bindings ?? []} error={error} />;
}

function WorkspaceConfiguration({ transport, bindings, error }: {
  transport: ConnectorRequest; bindings: GoogleBinding[]; error: string;
}) {
  const account = useGoogleWorkspaceConnection(transport);
  return <ApplicationPageStack><SetupGuide /><GoogleConnectionPanel account={account} canConnect={bindings.length > 0} />
    {error && <p role="alert">{error}</p>}
    {account.connected && bindings.map(binding => {
      const source = googleBindingSources[binding];
      const title = { contacts: "Contacts", gmail: "Gmail", calendar: "Calendar" }[source];
      return <ApplicationCard key={binding} header={<h2>{title}</h2>}>
        {account.connection?.granted_sources.includes(source) ? <><p>Access granted</p><SourceReview transport={transport} binding={binding} source={source} />{source === "gmail" && <Mailbox transport={transport} />}</> :
          <Button pending={account.pending === binding} disabled={!!account.pending || !!account.attempt}
            onClick={() => void account.connect(binding)}>Grant access to {title}</Button>}
      </ApplicationCard>;
    })}
  </ApplicationPageStack>;
}
