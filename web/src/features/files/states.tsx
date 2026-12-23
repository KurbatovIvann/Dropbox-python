import type { ReactNode } from "react";

import { WarningIcon } from "@/components/icons";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";

export function FilesSkeleton() {
  return (
    <div role="status" aria-label="Loading files" data-testid="files-skeleton">
      <div className="mb-8 h-7 animate-pulse rounded-lg bg-muted motion-reduce:animate-none md:h-11" />
      {["w-1/2", "w-2/5", "w-3/5", "w-1/3", "w-1/2"].map((width, row) => (
        <div key={row} className="flex h-14 items-center gap-3.5 border-b">
          <div className="h-8 w-7 rounded-md bg-muted" />
          <div className={`h-3 rounded-full bg-muted ${width}`} />
        </div>
      ))}
    </div>
  );
}

function Centered({ children }: { children: ReactNode }) {
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-3 py-10 text-center">
      {children}
    </div>
  );
}

export function NoFiles() {
  return (
    <Centered>
      <svg aria-hidden="true" viewBox="0 0 360 220" className="mb-2 w-64 max-w-full">
        <g transform="rotate(-9 110 90)">
          <path d="M70 24h64l26 26v110H70z" className="fill-kind-document" />
          <path d="M134 24l26 26h-26z" fill="#fff" fillOpacity=".5" />
        </g>
        <g transform="rotate(7 230 80)">
          <path d="M190 14h64l26 26v120h-90z" className="fill-kind-image" />
          <path d="M254 14l26 26h-26z" fill="#fff" fillOpacity=".5" />
        </g>
        <path
          d="M50 96a12 12 0 0 1 12-12h70l22 24h144a12 12 0 0 1 12 12v80a12 12 0 0 1-12 12H62a12 12 0 0 1-12-12z"
          className="fill-folder-back"
        />
        <path
          d="M36 134a10 10 0 0 1 10-12h268a10 10 0 0 1 10 12l-12 68a12 12 0 0 1-12 10H60a12 12 0 0 1-12-10z"
          className="fill-folder"
        />
      </svg>
      <h2 className="font-display text-2xl font-semibold tracking-tight">No files yet</h2>
      <p className="max-w-sm text-muted-foreground">
        Upload the first one, and it shows up here. Files can be up to 100 MB each.
      </p>
    </Centered>
  );
}

interface LoadFailedProps {
  error: Error;
  retrying: boolean;
  onRetry: () => void;
}

export function LoadFailed({ error, retrying, onRetry }: LoadFailedProps) {
  const reason =
    error instanceof ApiError && error.detail
      ? error.detail
      : "The server did not answer. Your files are safe, this page just cannot reach them.";
  return (
    <Centered>
      <div role="alert" data-testid="files-error" className="flex flex-col items-center gap-3">
        <span className="mb-2 flex size-18 items-center justify-center rounded-[1.25rem] bg-destructive/10 text-destructive">
          <WarningIcon className="size-9" />
        </span>
        <h2 className="font-display text-2xl font-semibold tracking-tight">
          Could not load your files.
        </h2>{" "}
        <p className="max-w-sm text-muted-foreground">{reason}</p>
        <Button className="mt-2" data-testid="files-retry" disabled={retrying} onClick={onRetry}>
          Retry
        </Button>
      </div>
    </Centered>
  );
}
