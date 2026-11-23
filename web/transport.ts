import type { StaticSiteIframeClient } from "@dev-mainsequence/command-center-sdk/embed";
import { connectorRequest } from "@dev-mainsequence/erp-connector-base/transport";

export type { ConnectorRequest } from "@dev-mainsequence/erp-connector-base/transport";

export function requestFrom(client: StaticSiteIframeClient) {
  return connectorRequest(client, import.meta.env.VITE_CONNECTOR_FASTAPI_RELEASE_UID, import.meta.env.DEV);
}
