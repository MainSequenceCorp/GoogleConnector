import type { ConnectorRequest } from "./transport";

export async function googleRead<T>(transport: ConnectorRequest, path: string, body?: object, signal?: AbortSignal): Promise<T> {
  const response = await transport("/api/connector/v1/" + path, {
    signal, method: body ? "POST" : "GET",
    ...(body ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) throw new Error(typeof data?.detail === "string" ? data.detail : "Could not load Google records. Try again.");
  return data;
}

export function lastMonth() {
  const now = Date.now();
  return { time_min: new Date(now - 30 * 86400000).toISOString(), time_max: new Date(now).toISOString() };
}
