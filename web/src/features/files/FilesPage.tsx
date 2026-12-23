import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { Alert } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ApiError, type FileItem } from "@/lib/api";

import { formatSize, formatUploadedAt } from "./format";
import { filesQuery } from "./queries";

interface FilesPageProps {
  /** Toolbar next to the heading, e.g. the Upload button. */
  actions?: ReactNode;
  /** Shown between the toolbar and the list, e.g. upload progress. */
  status?: ReactNode;
}

/** `/`: the signed-in user's files, newest first (the API already sorts them). */
export function FilesPage({ actions, status }: FilesPageProps) {
  return (
    <main className="flex min-w-0 flex-col gap-6 px-5 py-6 md:px-10 md:py-8">
      <div className="flex items-center justify-between gap-4">
        <h1 className="font-display text-4xl font-semibold tracking-tight">My files</h1>
        {actions}
      </div>
      {status}
      <FileListSection />
    </main>
  );
}

function FileListSection() {
  const files = useQuery(filesQuery);

  if (files.isPending) return <FilesSkeleton />;
  if (files.isError) {
    return (
      <Alert data-testid="files-error" className="flex items-center justify-between gap-4">
        <span>{loadErrorMessage(files.error)}</span>
        <Button
          variant="outline"
          size="sm"
          data-testid="files-retry"
          disabled={files.isFetching}
          onClick={() => void files.refetch()}
        >
          Retry
        </Button>
      </Alert>
    );
  }
  if (files.data.length === 0) {
    return (
      <p className="rounded-lg border border-dashed px-6 py-12 text-center text-muted-foreground">
        No files yet
      </p>
    );
  }
  return <FileTable items={files.data} />;
}

function loadErrorMessage(error: Error): string {
  const reason = error instanceof ApiError && error.detail ? ` ${error.detail}` : "";
  return `Could not load your files.${reason}`;
}

function FilesSkeleton() {
  return (
    <div
      role="status"
      aria-label="Loading files"
      data-testid="files-skeleton"
      className="flex flex-col gap-2"
    >
      {[0, 1, 2].map((row) => (
        <div key={row} className="h-10 animate-pulse rounded-md bg-muted" />
      ))}
    </div>
  );
}

function FileTable({ items }: { items: FileItem[] }) {
  return (
    <table className="w-full table-fixed text-sm" data-testid="files-table">
      <thead className="border-b text-left text-muted-foreground">
        <tr>
          <th scope="col" className="py-2 font-medium">
            Name
          </th>
          <th scope="col" className="w-28 py-2 text-right font-medium">
            Size
          </th>
          <th scope="col" className="w-56 py-2 pl-6 text-right font-medium">
            Uploaded
          </th>
        </tr>
      </thead>
      <tbody>
        {items.map((file) => (
          <tr key={file.id} className="border-b last:border-0" data-testid="file-row">
            <td className="truncate py-2 pr-4" title={file.name}>
              {file.name}
            </td>
            <td className="py-2 text-right whitespace-nowrap tabular-nums">
              {formatSize(file.size)}
            </td>
            <td className="py-2 pl-6 text-right whitespace-nowrap text-muted-foreground">
              <time dateTime={file.created_at}>{formatUploadedAt(file.created_at)}</time>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
