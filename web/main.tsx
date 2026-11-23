import { mountConnector } from "@dev-mainsequence/erp-connector-base";
import { Configuration } from "./Configuration";

mountConnector(document.getElementById("root")!, {
  Configuration,
  label: "Google Workspace",
  development: import.meta.env.DEV,
  localHostOrigin: import.meta.env.VITE_LOCAL_SITE_HOST_ORIGIN,
  commandCenterOrigin: import.meta.env.VITE_COMMAND_CENTER_ORIGIN,
});
