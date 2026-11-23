export const GOOGLE_CONTACTS_BINDING = "crm.google-contacts";
export const GOOGLE_GMAIL_BINDING = "crm.google-gmail";
export const GOOGLE_CALENDAR_BINDING = "crm.google-calendar";
export const GOOGLE_ACCOUNT_BINDING = "google-workspace.account";
export type GoogleBinding = typeof GOOGLE_CONTACTS_BINDING | typeof GOOGLE_GMAIL_BINDING | typeof GOOGLE_CALENDAR_BINDING;
export type GoogleConsentBinding = GoogleBinding | typeof GOOGLE_ACCOUNT_BINDING;
export type GoogleSource = "contacts" | "gmail" | "calendar";
export const googleBindingSources: Record<GoogleBinding, GoogleSource> = {
  [GOOGLE_CONTACTS_BINDING]: "contacts",
  [GOOGLE_GMAIL_BINDING]: "gmail",
  [GOOGLE_CALENDAR_BINDING]: "calendar",
};
const CONNECTOR_ROOT = "/api/connector/v1";

export type { ConnectorRequest } from "./transport";
import type { ConnectorRequest } from "./transport";

export interface GoogleConnection {
  uid: string;
  status: string;
  display_email: string;
  generation: number;
  granted_sources: GoogleSource[];
  revocation_status?: string | null;
}

export class GoogleContactsConnector {
  constructor(
    private transport: ConnectorRequest,
    private binding: GoogleConsentBinding = GOOGLE_CONTACTS_BINDING,
  ) {}

  private async request<T>(path: string, body?: Record<string, unknown>, signal?: AbortSignal, query?: Record<string, string>): Promise<T> {
    const url = new URL(`${CONNECTOR_ROOT}${path}`, "https://connector.invalid");
    if (!body) url.searchParams.set("binding", this.binding);
    if (query) Object.entries(query).forEach(([key, value]) => url.searchParams.set(key, value));
    const response = await this.transport( `${url.pathname}${url.search}`, {
      method: body ? "POST" : "GET",
      signal: AbortSignal.any([...(signal ? [signal] : []), AbortSignal.timeout(30_000)]),
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify({ ...body, binding: this.binding }) : undefined,
    });
    const payload = await response.json().catch(() => null);
    if (!response.ok || !payload) {
      const detail = payload?.error ?? payload?.detail;
      throw new Error(typeof detail === "string" ? detail : detail?.message ?? `Google Contacts request failed (${response.status}).`);
    }
    return payload as T;
  }

  async connection(signal?: AbortSignal) {
    const result = await this.request<{ items: GoogleConnection[] }>("/connections/", undefined, signal);
    return result.items[0] ?? null;
  }

  start() {
    return this.request<{ attempt_uid: string; authorization_url: string }>("/oauth/start/", {});
  }

  attempt(uid: string, signal?: AbortSignal) {
    return this.request<{ status: string }>(`/oauth/attempts/${encodeURIComponent(uid)}/`, undefined, signal);
  }

  complete(uid: string, signal?: AbortSignal) {
    return this.request<GoogleConnection>("/oauth/complete/", { attempt_uid: uid }, signal);
  }

  disconnect(uid: string) {
    return this.request<GoogleConnection>(`/connections/${encodeURIComponent(uid)}/disconnect/`, {});
  }

}
