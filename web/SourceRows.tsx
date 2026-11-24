import type { ReactNode } from "react";
import { Button } from "@dev-mainsequence/command-center-sdk/controls";
import { DataTable, ResourceIconLabelCell } from "@dev-mainsequence/command-center-sdk/views";

export function SourceRows<T>({ rows, heading, id, label, detail, review, pending, busy, eligible, action = "Review", actionHeading = "Action" }: {
  rows: readonly T[]; heading: string; id: (row: T) => string; label: (row: T) => string;
  action?: string; actionHeading?: string;
  detail: (row: T) => ReactNode; review: (row: T) => void; pending?: string; busy?: boolean; eligible?: (row: T) => boolean;
}) {
  return <DataTable items={rows} getId={id} presentation="auto" columns={[
    { id: "source", header: heading, importance: "primary", renderCell: row =>
      <ResourceIconLabelCell label={label(row)} meta={detail(row)} /> },
    { id: "review", header: actionHeading, importance: "secondary", renderCell: row =>
      <Button size="small" aria-label={action + " " + label(row)} pending={pending === id(row)}
        disabled={busy || (eligible && !eligible(row))} onClick={() => review(row)}>{action}</Button> },
  ]} />;
}
