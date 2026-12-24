import { Link } from "@tanstack/react-router";
import { useState } from "react";

import { FileIcon } from "@/components/FileIcon";
import { CheckIcon, ChevronIcon, CloseIcon } from "@/components/icons";
import { PULSE } from "@/components/page-states";
import { Button } from "@/components/ui/button";
import { fileKind, KIND_BACKGROUND, type FileKind } from "@/lib/file-kind";
import { cn } from "@/lib/utils";

import { isActive, type Destination, type UploadEntry, type Uploads } from "./use-uploads";

/** Every upload with its progress or result, in the corner, whichever page is open. */
export function UploadTray({ uploads }: { uploads: Uploads }) {
  const [collapsed, setCollapsed] = useState(false);
  const { entries } = uploads;
  if (entries.length === 0) return null;

  const active = entries.filter(isActive).length;
  // Once nothing moves any more, what needs attention comes first.
  const shown =
    active > 0
      ? entries
      : entries.toSorted((a, b) => Number(b.status === "failed") - Number(a.status === "failed"));
  return (
    <section
      aria-label="Uploads"
      className="fixed inset-x-4 bottom-37 z-20 overflow-hidden rounded-2xl border bg-card text-card-foreground shadow-xl md:inset-x-auto md:right-6 md:bottom-6 md:w-100"
    >
      <div className="flex items-center py-1 pr-1 pl-4">
        <h2 className="flex-1 font-semibold" aria-live="polite">
          {title(entries, active)}
        </h2>
        <Button
          variant="ghost"
          size="icon"
          aria-label={collapsed ? "Show uploads" : "Hide uploads"}
          aria-expanded={!collapsed}
          data-testid="upload-collapse"
          onClick={() => {
            setCollapsed(!collapsed);
          }}
        >
          <ChevronIcon className={cn(collapsed && "rotate-180")} />
        </Button>
        {active === 0 && (
          <Button
            variant="ghost"
            size="icon"
            aria-label="Close uploads"
            data-testid="upload-close"
            onClick={uploads.clear}
          >
            <CloseIcon />
          </Button>
        )}
      </div>
      <ul
        hidden={collapsed}
        className="max-h-[40dvh] overflow-y-auto"
        data-testid="upload-status-list"
      >
        {shown.map((entry) => (
          <UploadLine
            key={entry.key}
            entry={entry}
            onDismiss={() => {
              uploads.dismiss(entry.key);
            }}
          />
        ))}
      </ul>
    </section>
  );
}

function title(entries: UploadEntry[], active: number): string {
  if (active > 0) return active === 1 ? "Uploading 1 file" : `Uploading ${String(active)} files`;
  const failed = entries.filter((entry) => entry.status === "failed").length;
  if (failed === 0) return "Uploads finished";
  return failed === 1 ? "1 upload failed" : `${String(failed)} uploads failed`;
}

function UploadLine({ entry, onDismiss }: { entry: UploadEntry; onDismiss: () => void }) {
  const kind = fileKind(entry.name, null);
  // Once every byte is sent, only the server's check is left: too late to cancel.
  const canCancel =
    entry.status === "waiting" || (entry.status === "uploading" && entry.progress < 1);
  return (
    <li
      data-testid="upload-entry"
      data-status={entry.status}
      className="flex min-h-16 items-center gap-3 border-t py-2 pr-1 pl-4"
    >
      <FileIcon kind={kind} className="size-8" />
      <div className="min-w-0 flex-1">
        <p className="truncate font-medium" title={entry.name}>
          {entry.name}
        </p>
        <UploadState entry={entry} kind={kind} />
      </div>
      {entry.status === "done" && <CheckIcon className="mr-3" />}
      {canCancel && (
        <Button
          variant="ghost"
          size="icon"
          aria-label={`Cancel ${entry.name}`}
          data-testid="upload-cancel"
          onClick={onDismiss}
        >
          <CloseIcon />
        </Button>
      )}
      {entry.status === "failed" && (
        <Button
          variant="ghost"
          size="icon"
          aria-label={`Dismiss the error for ${entry.name}`}
          data-testid="upload-dismiss"
          onClick={onDismiss}
        >
          <CloseIcon />
        </Button>
      )}
    </li>
  );
}

function UploadState({ entry, kind }: { entry: UploadEntry; kind: FileKind }) {
  const folder = entry.to.name ?? "its folder";
  switch (entry.status) {
    case "waiting":
      return <p className="truncate text-sm text-muted-foreground">Waiting to go to {folder}</p>;
    case "done":
      return (
        <p className="flex min-w-0 gap-1 text-sm text-muted-foreground">
          <span role="status">Uploaded</span> to <FolderLink to={entry.to} name={folder} />
        </p>
      );
    case "failed":
      return (
        <p role="alert" className="text-sm text-destructive">
          {entry.error}
        </p>
      );
    case "uploading": {
      const percent = Math.round(entry.progress * 100);
      // Every byte is there, and the server looks at the file.
      const isChecking = entry.progress === 1;
      return (
        <div className="flex items-center gap-2.5 text-sm text-muted-foreground">
          <span className="max-w-1/2 truncate">To {folder}</span>
          <div
            role="progressbar"
            aria-label={`Uploading ${entry.name}`}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent}
            className="h-1.5 flex-1 overflow-hidden rounded-full bg-muted"
          >
            <div
              className={cn(
                "h-full transition-[width]",
                KIND_BACKGROUND[kind],
                isChecking && PULSE,
              )}
              style={{ width: `${String(percent)}%` }}
            />
          </div>
          {isChecking ? (
            <span>Finishing</span>
          ) : (
            <span className="w-10 text-right tabular-nums">{percent}%</span>
          )}
        </div>
      );
    }
  }
}

function FolderLink({ to, name }: { to: Destination; name: string }) {
  const className =
    "truncate rounded-sm font-medium text-foreground underline underline-offset-4 outline-none focus-visible:ring-[3px] focus-visible:ring-ring";
  return to.id === null ? (
    <Link to="/" className={className}>
      {name}
    </Link>
  ) : (
    <Link to="/folders/$folderId" params={{ folderId: to.id }} className={className}>
      {name}
    </Link>
  );
}
