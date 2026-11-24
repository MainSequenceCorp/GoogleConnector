import { useEffect, useState } from "react";
import { Button } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { DataTable } from "@dev-mainsequence/command-center-sdk/views";
import { LabelRules } from "./LabelRules";
import { MailImport } from "./MailImport";
import { MailJobSettings } from "./MailJobSettings";
import { importWorkflows, type GoogleConnection, type ImportBinding } from "./account-api";
import type { ConnectorRequest } from "./transport";

export function EmailImports({ transport, bindings, account, canManageJob, openAccount }: {
  transport: ConnectorRequest; bindings: ImportBinding[]; account: GoogleConnection | null;
  canManageJob: boolean; openAccount: () => void;
}) {
  const [detail, setDetail] = useState<ImportBinding | "rules" | "settings">();
  const [erpOrigin, setErpOrigin] = useState<string | undefined>(
    import.meta.env.DEV && window.parent === window ? import.meta.env.VITE_LOCAL_SITE_HOST_ORIGIN : undefined,
  );
  useEffect(() => {
    if (window.parent === window) return;
    function receiveOrigin(event: MessageEvent) {
      if (event.source === window.parent && event.data === "erp.documentationOrigin" &&
          /^https?:\/\//.test(event.origin)) setErpOrigin(event.origin);
    }
    window.addEventListener("message", receiveOrigin);
    // The immediate parent is ERP. The top window can be Command Center on another origin.
    window.parent.postMessage("erp.requestDocumentationOrigin", "*");
    return () => window.removeEventListener("message", receiveOrigin);
  }, []);
  function guideLink(label: string, path: string) {
    return erpOrigin ? <a className="workspace-guide-link" href={new URL(path, erpOrigin).href}
      target="_blank" rel="noopener noreferrer" aria-label={label + " (opens ERP guide in a new tab)"}>{label}</a> : label;
  }
  const allowed = account?.status === "connected" && account.granted_sources.includes("gmail") && !!bindings.length;
  const back = <Button size="small" variant="ghost" onClick={() => setDetail(undefined)}>Back to email imports</Button>;
  if (detail) return <ApplicationPageStack><div>{back}</div>
    {detail === "settings" && canManageJob ? <MailJobSettings transport={transport} /> :
      detail === "rules" && allowed ? <LabelRules transport={transport} account={account} /> :
      detail !== "rules" && detail !== "settings" && allowed && bindings.includes(detail) ?
        <><h3 className="workspace-copy">{importWorkflows[detail].title}</h3><MailImport transport={transport} binding={detail} canManageJob={canManageJob} /></> : null}
  </ApplicationPageStack>;
  return <ApplicationPageStack>
    <div className="workspace-heading"><h3 className="workspace-copy">Import workflows</h3><div className="workspace-account">
      {allowed && <Button size="small" onClick={() => setDetail("rules")}>Label rules</Button>}
      {canManageJob && <Button size="small" onClick={() => setDetail("settings")}>Import settings</Button>}
    </div></div>
    {allowed ? <DataTable items={bindings} getId={key => key} presentation="auto" columns={[
      { id: "workflow", header: "Workflow", importance: "primary", renderCell: key =>
        guideLink(importWorkflows[key].title, importWorkflows[key].guide) },
      { id: "inbox", header: "Inbox", importance: "secondary", renderCell: key =>
        guideLink(importWorkflows[key].inbox, importWorkflows[key].guide + "#" + importWorkflows[key].inboxSection) },
      { id: "sent", header: "Sent", importance: "secondary", renderCell: key =>
        guideLink(importWorkflows[key].sent, importWorkflows[key].guide + "#" + importWorkflows[key].sentSection) },
      { id: "manage", header: "Settings and reviews", importance: "secondary", renderCell: key =>
        <Button size="small" aria-label={"Manage " + importWorkflows[key].title} onClick={() => setDetail(key)}>Manage</Button> },
    ]} /> : bindings.length ? <><p>Google approval is needed to read Gmail for these imports.</p>
      <div><Button size="small" onClick={openAccount}>View account access</Button></div></> : <p>No email import workflows are enabled for your account.</p>}
  </ApplicationPageStack>;
}
