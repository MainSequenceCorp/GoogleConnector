import { createContext } from "react";
import type { StaticSiteIframeClient } from "@dev-mainsequence/command-center-sdk/embed";

export const MailCatalogClient = createContext<StaticSiteIframeClient | null>(null);

type CatalogModel = { model: string; thinking_levels: string[]; default_thinking?: string };
type Credential = {
  uid: string; user_uid: string; organization_environment_uid: string;
  authenticated: boolean; custom_id: string; default_model?: string; models?: CatalogModel[];
};
type Provider = {
  enabled: boolean; provider: string; default_model?: string; configured_credentials?: Credential[]; models: CatalogModel[];
};
export type ModelChoice = {
  uid: string; display_name: string; credential_uid?: string; custom_id?: string; provider?: string; preferred?: boolean; model?: string; thinking_level?: string;
};

export async function personalModels(
  client: StaticSiteIframeClient, environment: string, owner: string, term: string, signal: AbortSignal,
) {
  const url = new URL("/api/v1/model-providers/", window.location.origin);
  url.searchParams.set("organization_environment_uid", environment);
  const response = await client.sendPlatformRequest(new Request(url, { headers: { accept: "application/json" }, signal }));
  if (!response.ok) throw new Error("Could not load your Main Sequence model providers.");
  const { providers }: { providers: Provider[] } = await response.json();
  const items: ModelChoice[] = [];
  const credentials = new Set<string>();
  for (const provider of providers.filter(p => p.enabled)) {
    for (const credential of provider.configured_credentials ?? []) {
      if (!credential.authenticated || credential.user_uid !== owner || credential.organization_environment_uid !== environment) continue;
      credentials.add(credential.uid);
      for (const model of credential.models ?? provider.models) {
        for (const level of model.thinking_levels.length ? model.thinking_levels : [""]) {
          const label = `${credential.custom_id} · ${provider.provider} / ${model.model} · ${level || "provider default"}`;
          if (label.toLowerCase().includes(term.trim().toLowerCase())) {
            items.push({ uid: JSON.stringify([credential.uid, model.model, level]), display_name: label,
              credential_uid: credential.uid, provider: provider.provider, custom_id: credential.custom_id, model: model.model, thinking_level: level,
              preferred: model.model === (credential.default_model ?? provider.default_model) && level === (model.default_thinking ?? model.thinking_levels[0] ?? "") });
          }
        }
      }
    }
  }
  if (credentials.size === 1) items.sort((a, b) => Number(!!b.preferred) - Number(!!a.preferred));
  else items.forEach(item => { item.preferred = false; });
  return { items: items.slice(0, 50), more: items.length > 50 };
}
