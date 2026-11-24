import { useContext, useEffect, useState } from "react";
import { Button } from "@dev-mainsequence/command-center-sdk/controls";
import { ApplicationPageStack } from "@dev-mainsequence/command-center-sdk/layout";
import { ResourcePicker } from "@dev-mainsequence/command-center-sdk/views";
import { FormField } from "./FormField";
import type { ConnectorRequest } from "./transport";

import { MailCatalogClient, personalModels, type ModelChoice as Profile } from "./MailCatalog";
type Settings = { version: number; owner_uid: string; environment_uid: string; model_profile: Profile | null; daily_time_utc: string };
const optionKey = (profile: Profile) => profile.credential_uid
  ? JSON.stringify([profile.credential_uid, profile.model, profile.thinking_level]) : profile.uid;
const root = "/api/connector/v1/mail-import/job/";

async function request<T>(
  transport: ConnectorRequest,
  path: string,
  method = "GET",
  body?: object,
  signal?: AbortSignal,
): Promise<T> {
  const response = await transport(root + path, {
    method,
    signal,
    ...(body
      ? { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }
      : {}),
  });
  const data = await response.json();
  if (!response.ok)
    throw new Error(
      typeof data.detail === "string" ? data.detail : "Check the extraction Job configuration.",
    );
  return data;
}

export function MailJobSettings({
  transport,
  onSaved,
}: {
  transport: ConnectorRequest;
  onSaved?: () => void;
}) {
  const catalogClient = useContext(MailCatalogClient);
  const [saved, setSaved] = useState<Settings>(),
    [selected, select] = useState<Profile | null>(null);
  const [search, setSearch] = useState(""),
    [options, setOptions] = useState<Profile[]>([]),
    [more, setMore] = useState(false);
  const [reload, setReload] = useState(0),
    [busy, setBusy] = useState(false),
    [loading, setLoading] = useState(false);
  const [error, setError] = useState(""),
    [listError, setListError] = useState(""),
    [message, setMessage] = useState("");
  useEffect(() => {
    const ctl = new AbortController();
    request<Settings>(transport, "", "GET", undefined, ctl.signal)
      .then((data) => {
        if (!ctl.signal.aborted) {
          setSaved(data);
          select(data.model_profile);
          setError("");
        }
      })
      .catch((e) => {
        if (!ctl.signal.aborted) setError(e.message);
      });
    return () => ctl.abort();
  }, [transport, reload]);
  useEffect(() => {
    const ctl = new AbortController();
    setLoading(true);
    setListError("");
    setOptions([]);
    if (!saved) return;
    const timer = setTimeout(() => {
      const result = catalogClient ? personalModels(catalogClient, saved.environment_uid, saved.owner_uid, search, ctl.signal) : request<{ items: Profile[]; more: boolean }>(
        transport,
        "models/?search=" + encodeURIComponent(search),
        "GET",
        undefined,
        ctl.signal,
      );
      result.then((data) => {
          if (!ctl.signal.aborted) {
            setOptions(data.items);
            if (!search && !saved.model_profile) {
              const preferred = data.items.find(item => item.preferred);
              if (preferred) select(previous => previous ?? preferred);
            }
            setMore(data.more);
          }
        })
        .catch((e) => {
          if (!ctl.signal.aborted) setListError(e.message);
        })
        .finally(() => {
          if (!ctl.signal.aborted) setLoading(false);
        });
    }, 150);
    return () => {
      clearTimeout(timer);
      ctl.abort();
    };
  }, [transport, search, reload, saved, catalogClient]);
  async function change(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save.");
    } finally {
      setBusy(false);
    }
  }
  const rows =
    selected && !options.some((p) => optionKey(p) === optionKey(selected)) ? [selected, ...options] : options;
  return (
    <ApplicationPageStack>
      <h3 className="workspace-copy">Import settings</h3>
        {saved && <p>Daily imports start at {saved.daily_time_utc} UTC.</p>}
        <FormField
          label="Analysis model"
          help="Choose your Main Sequence subscription, model and thinking level for this mailbox."
        >
          <ResourcePicker
            searchable
            fullWidth
            ariaLabel="Analysis model"
            placeholder="Choose your subscription and model"
            searchValue={search}
            onSearchValueChange={setSearch}
            loading={loading}
            options={rows.map((p) => ({ value: optionKey(p), label: p.display_name }))}
            value={selected ? optionKey(selected) : null}
            onValueChange={(uid) => select(rows.find((p) => optionKey(p) === uid) ?? null)}
          />
        </FormField>
        {!loading && !options.length && !listError && (
          <p>
            {search
              ? "No matching models."
              : "In Main Sequence Model providers, connect your subscription and share it with Google Workspace and the mailbox worker."}
          </p>
        )}
        {more && <p>Search by subscription, model or thinking level.</p>}
        {listError && <p role="alert">{listError}</p>}
        <Button
          variant="primary"
          disabled={busy || !selected || !saved || (!!saved.model_profile && optionKey(selected) === optionKey(saved.model_profile))}
          onClick={() =>
            void change(async () => {
              const updated = await request<Settings>(transport, "", "PUT", {
                expected_version: saved!.version,
                ...(selected!.credential_uid ? {
                  choice: { credential_uid: selected!.credential_uid, provider: selected!.provider, custom_id: selected!.custom_id, model: selected!.model, thinking_level: selected!.thinking_level },
                } : { model_profile_uid: selected!.uid }),
              });
              setSaved(updated);
              select(updated.model_profile);
              setMessage("Analysis model saved.");
              onSaved?.();
            })
          }
        >
          Save analysis model
        </Button>
        {error && (
          <div role="alert">
            {error}{" "}
            <Button disabled={busy} onClick={() => setReload((v) => v + 1)}>
              Reload settings
            </Button>
          </div>
        )}
        {message && <p role="status">{message}</p>}
    </ApplicationPageStack>
  );
}
