import { randomBytes, randomUUID, generateKeyPairSync } from "node:crypto";

export const development = {
    label: "GoogleConnector",
    portSetting: "ERP_LOCAL_GOOGLE_CONNECTOR_PORT",
    defaultPort: 38801,
    entrypoint: ["api.app.local:app"],
    migration: ["-m", "src.oauth_migrate"],
    tokenSetting: "ERP_GOOGLE_CONTACTS_LOCAL_TOKEN",
  sitePort: 38795,
};

const key = () => randomBytes(32).toString("base64url");

export function createCredentials() {
  const pair = generateKeyPairSync("ed25519", {
    privateKeyEncoding: { type: "pkcs8", format: "pem" },
    publicKeyEncoding: { type: "spki", format: "pem" },
  });
  return {
    ERP_GOOGLE_CONTACTS_INSTALLATION_UID: randomUUID(),
    ERP_GOOGLE_CONTACTS_CRM_RELEASE_UID: randomUUID(),
    ERP_GOOGLE_CONTACTS_LOCAL_TOKEN: key(),
    GOOGLE_CONNECTOR_ENCRYPTION_KEY: key(),
    ERP_GOOGLE_CONNECTOR_REQUEST_PRIVATE_KEY: pair.privateKey.replaceAll("\n", "\\n"),
    ERP_GOOGLE_CONNECTOR_REQUEST_PUBLIC_KEY: pair.publicKey.replaceAll("\n", "\\n"),
  };
}

export function environment({ release, origin, apiOrigin, credentials }) {
  const { ERP_GOOGLE_CONNECTOR_REQUEST_PRIVATE_KEY, GOOGLE_CONNECTOR_ENCRYPTION_KEY, ...shared } = credentials;
  const settings = {
    ...shared, ERP_GOOGLE_CONTACTS_LOCAL_ENABLED: "1", ERP_GOOGLE_CONTACTS_LOCAL_ALLOW_UNCONFIGURED: "1",
    ERP_GOOGLE_CONTACTS_CONNECTOR_RELEASE_UID: release, ERP_GOOGLE_CONTACTS_CONNECTOR_LOCAL_ORIGIN: origin,
    ERP_GOOGLE_CONTACTS_CRM_LOCAL_ORIGIN: apiOrigin, ERP_GOOGLE_CONTACTS_SETTINGS_LOCAL_ORIGIN: apiOrigin,
  };
  return { api: { ...settings, ERP_GOOGLE_CONNECTOR_REQUEST_PRIVATE_KEY }, connector: { ...settings, GOOGLE_CONNECTOR_ENCRYPTION_KEY } };
}
