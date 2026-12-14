import { useId, useRef, type ChangeEvent } from "react";

import { Button } from "@/components/ui/button";

import type { Uploads } from "./use-uploads";

/** The Upload button: opens the file picker and starts one upload per pick. */
export function UploadButton({ uploads }: { uploads: Uploads }) {
  const input = useRef<HTMLInputElement>(null);
  const inputId = useId();

  function onPick(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    // Reset so picking the same file again fires `change` again.
    event.target.value = "";
    if (file) uploads.start(file);
  }

  return (
    <>
      <label htmlFor={inputId} className="sr-only">
        Choose a file to upload
      </label>
      <input
        ref={input}
        id={inputId}
        type="file"
        className="hidden"
        data-testid="upload-input"
        onChange={onPick}
      />
      <Button
        data-testid="upload-button"
        disabled={uploads.busy}
        onClick={() => input.current?.click()}
      >
        {uploads.busy ? "Uploading…" : "Upload"}
      </Button>
    </>
  );
}

/** One line per upload: a progress bar while it runs, a readable error if it fails. */
export function UploadStatusList({ uploads }: { uploads: Uploads }) {
  if (uploads.entries.length === 0) return null;
  return (
    <ul className="flex flex-col gap-2" aria-label="Uploads" data-testid="upload-status-list">
      {uploads.entries.map((entry) => (
        <li
          key={entry.key}
          data-testid="upload-entry"
          data-status={entry.status}
          className={
            entry.status === "failed"
              ? "flex items-center justify-between gap-4 rounded-lg border border-destructive/50 px-4 py-3 text-sm"
              : "flex items-center gap-4 rounded-lg border px-4 py-3 text-sm"
          }
        >
          <span className="min-w-0 flex-1 truncate font-medium" title={entry.name}>
            {entry.name}
          </span>
          {entry.status === "uploading" && (
            <UploadProgress name={entry.name} value={entry.progress} />
          )}
          {entry.status === "done" && (
            <span role="status" className="text-muted-foreground">
              Uploaded
            </span>
          )}
          {entry.status === "failed" && (
            <>
              <span role="alert" className="text-destructive">
                {entry.error}
              </span>
              <Button
                variant="ghost"
                size="sm"
                data-testid="upload-dismiss"
                aria-label={`Dismiss the error for ${entry.name}`}
                onClick={() => {
                  uploads.dismiss(entry.key);
                }}
              >
                Dismiss
              </Button>
            </>
          )}
        </li>
      ))}
    </ul>
  );
}

function UploadProgress({ name, value }: { name: string; value: number }) {
  const percent = Math.round(value * 100);
  return (
    <div className="flex items-center gap-3">
      <div
        role="progressbar"
        aria-label={`Uploading ${name}`}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        className="h-2 w-40 overflow-hidden rounded-full bg-muted"
      >
        <div
          className="h-full bg-primary transition-[width]"
          style={{ width: `${String(percent)}%` }}
        />
      </div>
      <span className="w-10 text-right text-muted-foreground tabular-nums">{percent}%</span>
    </div>
  );
}
