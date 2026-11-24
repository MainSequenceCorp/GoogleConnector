import { useEffect, useMemo, useRef, useState } from "react";
import { GoogleWorkspaceAccount, type ConnectorRequest, type GoogleConnection } from "./account-api";

interface Attempt { uid: string; url: string; deadline: number; needsLink: boolean }
const message = (cause: unknown) => cause instanceof Error ? cause.message : "Google Workspace is unavailable.";

export function useGoogleWorkspaceConnection(transport: ConnectorRequest) {
  const connector = useMemo(() => new GoogleWorkspaceAccount(transport), [transport]);
  const [connection, setConnection] = useState<GoogleConnection | null>(null);
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState<"connect" | "disconnect" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const authorizationTab = useRef<Window | null>(null);
  useEffect(() => () => { authorizationTab.current?.close(); authorizationTab.current = null; }, []);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    void connector.connection(controller.signal).then(result => {
      if (!controller.signal.aborted) setConnection(result);
    }).catch(cause => {
      if (!controller.signal.aborted) setError(message(cause));
    }).finally(() => {
      if (!controller.signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [connector, reload]);

  useEffect(() => {
    if (!attempt) return;
    const controller = new AbortController();
    let timer: number;
    async function check(current: Attempt) {
      try {
        if (Date.now() >= current.deadline) throw new Error("Google authorization expired. Start again.");
        const { status } = await connector.attempt(current.uid, controller.signal);
        if (controller.signal.aborted) return;
        if (status === "ready" || status === "completed") {
          const connected = status === "completed" ? await connector.connection(controller.signal) : await connector.complete(current.uid, controller.signal).catch(async cause => {
            if (controller.signal.aborted) throw cause;
            const result = await connector.attempt(current.uid, controller.signal);
            if (result.status !== "completed") throw cause;
            const recovered = await connector.connection(controller.signal);
            if (!recovered) throw cause;
            return recovered;
          });
          if (!controller.signal.aborted) {
            if (!connected) throw new Error("Could not load the authorized Google account.");
            setConnection(connected);
            authorizationTab.current?.close();
            authorizationTab.current = null;
            setAttempt(null);
          }
        } else if (["failed", "expired", "cancelled"].includes(status)) {
          throw new Error("Google authorization did not complete. Start again.");
        } else if (!current.needsLink && authorizationTab.current?.closed) {
          setAttempt({ ...current, needsLink: true });
        } else timer = window.setTimeout(() => void check(current), 1000);
      } catch (cause) {
        if (!controller.signal.aborted) {
          authorizationTab.current?.close();
          authorizationTab.current = null;
          setError(message(cause));
          setAttempt(null);
        }
      }
    }
    timer = window.setTimeout(() => void check(attempt), 1000);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [attempt, connector]);

  async function connect() {
    setPending("connect");
    setError(null);
    let tab: Window | null = null;
    try {
      tab = window.open("about:blank", "_blank");
      if (tab) tab.opener = null;
    } catch {
      tab?.close();
      tab = null;
    }
    authorizationTab.current = tab;
    try {
      const next = await connector.start();
      const url = new URL(next.authorization_url);
      if (url.origin !== "https://accounts.google.com") throw new Error("Google returned an invalid authorization address.");
      try {
        if (tab && !tab.closed) tab.location.replace(url.href);
      } catch {
        tab?.close();
        authorizationTab.current = tab = null;
      }
      setAttempt({ uid: next.attempt_uid, url: url.href, deadline: Date.now() + next.expires_in_seconds * 1000, needsLink: !tab || tab.closed });
    } catch (cause) { tab?.close(); authorizationTab.current = null; setError(message(cause)); }
    finally { setPending(null); }
  }

  async function disconnect() {
    if (!connection) return;
    setPending("disconnect");
    setError(null);
    try { setConnection(await connector.disconnect(connection.uid)); }
    catch (cause) { setError(message(cause)); }
    finally { setPending(null); }
  }

  const connected = connection?.status === "connected";
  const closing = ["closing", "disconnect_pending"].includes(connection?.status ?? "");
  return { connection, connected, closing, loading, pending, error, attempt, connect, disconnect, reload: () => setReload(value => value + 1) };
}
