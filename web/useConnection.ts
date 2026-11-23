import { useEffect, useMemo, useState } from "react";
import { GOOGLE_ACCOUNT_BINDING, GoogleContactsConnector, type ConnectorRequest, type GoogleConnection, type GoogleConsentBinding } from "./account-api";

interface Attempt { uid: string; url: string; deadline: number; binding: GoogleConsentBinding }
const message = (cause: unknown) => cause instanceof Error ? cause.message : "Google Workspace is unavailable.";

export function useGoogleWorkspaceConnection(transport: ConnectorRequest) {
  const connector = useMemo(() => new GoogleContactsConnector(transport, GOOGLE_ACCOUNT_BINDING), [transport]);
  const [connection, setConnection] = useState<GoogleConnection | null>(null);
  const [attempt, setAttempt] = useState<Attempt | null>(null);
  const [loading, setLoading] = useState(true);
  const [pending, setPending] = useState<GoogleConsentBinding | "disconnect" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reload, setReload] = useState(0);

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
    const scoped = new GoogleContactsConnector(transport, attempt.binding);
    const controller = new AbortController();
    let timer: number;
    async function check(current: Attempt) {
      try {
        if (Date.now() >= current.deadline) throw new Error("Google authorization expired. Start again.");
        const { status } = await scoped.attempt(current.uid, controller.signal);
        if (controller.signal.aborted) return;
        if (status === "ready") {
          const connected = await scoped.complete(current.uid, controller.signal).catch(async cause => {
            if (controller.signal.aborted) throw cause;
            const result = await scoped.attempt(current.uid, controller.signal);
            if (result.status !== "completed") throw cause;
            const recovered = await connector.connection(controller.signal);
            if (!recovered) throw cause;
            return recovered;
          });
          if (!controller.signal.aborted) {
            setConnection(connected);
            setAttempt(null);
          }
        } else if (["failed", "expired", "cancelled", "completed"].includes(status)) {
          throw new Error("Google authorization did not complete. Start again.");
        } else timer = window.setTimeout(() => void check(current), 1000);
      } catch (cause) {
        if (!controller.signal.aborted) {
          setError(message(cause));
          setAttempt(null);
        }
      }
    }
    timer = window.setTimeout(() => void check(attempt), 1000);
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [attempt, connector, transport]);

  async function connect(binding: GoogleConsentBinding) {
    setPending(binding);
    setError(null);
    try {
      const next = await new GoogleContactsConnector(transport, binding).start();
      const url = new URL(next.authorization_url);
      if (url.origin !== "https://accounts.google.com") throw new Error("Google returned an invalid authorization address.");
      setAttempt({ uid: next.attempt_uid, url: url.href, deadline: Date.now() + 10 * 60_000, binding });
    } catch (cause) { setError(message(cause)); }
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
