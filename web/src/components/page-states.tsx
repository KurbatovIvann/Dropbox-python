import type { ReactNode } from "react";

import { WarningIcon } from "@/components/icons";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";

export function RowsSkeleton() {
  return ["w-1/2", "w-2/5", "w-3/5", "w-1/3", "w-1/2"].map((width, row) => (
    <div key={row} className="flex h-14 items-center gap-3.5 border-b">
      <div className="h-8 w-7 rounded-md bg-muted" />
      <div className={`h-3 rounded-full bg-muted ${width}`} />
    </div>
  ));
}

export function Centered({ children }: { children: ReactNode }) {
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-3 py-10 text-center">
      {children}
    </div>
  );
}

interface LoadFailedProps {
  title: string;
  /** Test ids: `<name>-error` and `<name>-retry`. */
  name: string;
  error: Error;
  retrying: boolean;
  onRetry: () => void;
}

export function LoadFailed({ title, name, error, retrying, onRetry }: LoadFailedProps) {
  const reason =
    error instanceof ApiError && error.detail
      ? error.detail
      : "The server did not answer. Your files are safe, this page just cannot reach them.";
  return (
    <Centered>
      <div role="alert" data-testid={`${name}-error`} className="flex flex-col items-center gap-3">
        <span className="mb-2 flex size-18 items-center justify-center rounded-[1.25rem] bg-destructive/10 text-destructive">
          <WarningIcon className="size-9" />
        </span>
        <h2 className="font-display text-2xl font-semibold tracking-tight">{title}</h2>{" "}
        <p className="max-w-sm text-muted-foreground">{reason}</p>
        <Button
          className="mt-2"
          data-testid={`${name}-retry`}
          disabled={retrying}
          onClick={onRetry}
        >
          Retry
        </Button>
      </div>
    </Centered>
  );
}
