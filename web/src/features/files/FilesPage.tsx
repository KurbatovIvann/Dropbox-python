import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { GridIcon, ListIcon } from "@/components/icons";
import type { FileItem } from "@/lib/api";
import { fileKind, type FileKind } from "@/lib/file-kind";
import { readChoice, saveChoice } from "@/lib/stored-choice";

import { FileGrid, FileTable } from "./FileList";
import { formatSize } from "./format";
import { filesQuery } from "./queries";
import { FilesSkeleton, LoadFailed, NoFiles } from "./states";
import { groupByKind } from "./storage-strip";
import { StorageStrip } from "./StorageStrip";

interface FilesPageProps {
  /** Toolbar next to the heading, e.g. the Upload button. */
  actions?: ReactNode;
  /** Shown between the toolbar and the list, e.g. upload progress. */
  status?: ReactNode;
}

const VIEWS = ["list", "grid"] as const;
type View = (typeof VIEWS)[number];
const VIEW_KEY = "komora-files-view";

/** `/`: the signed-in user's files, newest first (the API already sorts them). */
export function FilesPage({ actions, status }: FilesPageProps) {
  const files = useQuery(filesQuery);
  const [view, setView] = useState(() => readChoice<View>(VIEW_KEY, VIEWS, "list"));
  const items = files.data ?? [];
  const hasFiles = files.isSuccess && items.length > 0;

  function changeView(next: View) {
    saveChoice(VIEW_KEY, next);
    setView(next);
  }

  return (
    <main className="flex min-h-[calc(100dvh-3.75rem)] min-w-0 flex-col gap-6 px-5 py-6 md:min-h-dvh md:px-10 md:py-8">
      <div className="flex items-center justify-between gap-4">
        <div className="flex min-w-0 gap-x-4 max-md:flex-col md:items-baseline">
          <h1 className="font-display text-4xl font-semibold tracking-tight">Files</h1>
          {hasFiles && <Summary items={items} />}
        </div>
        <div className="flex items-center gap-2">
          {hasFiles && <ViewSwitch view={view} onChange={changeView} />}
          {actions}
        </div>
      </div>
      {status}
      {files.isPending && <FilesSkeleton />}
      {files.isError && (
        <LoadFailed
          error={files.error}
          retrying={files.isFetching}
          onRetry={() => void files.refetch()}
        />
      )}
      {files.isSuccess && !hasFiles && <NoFiles />}
      {hasFiles && <Files items={items} view={view} />}
    </main>
  );
}

function Summary({ items }: { items: FileItem[] }) {
  const size = items.reduce((sum, file) => sum + file.size, 0);
  return (
    <p className="text-muted-foreground tabular-nums" data-testid="files-summary">
      {items.length} {items.length === 1 ? "file" : "files"}, {formatSize(size)}
    </p>
  );
}

function ViewSwitch({ view, onChange }: { view: View; onChange: (view: View) => void }) {
  return (
    <div role="group" aria-label="View" className="flex rounded-lg border">
      {VIEWS.map((option) => (
        <button
          key={option}
          type="button"
          aria-label={option === "list" ? "List view" : "Grid view"}
          aria-pressed={view === option}
          data-testid={`view-${option}`}
          className="flex size-11 items-center justify-center rounded-[0.5625rem] outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring aria-pressed:bg-selected"
          onClick={() => {
            onChange(option);
          }}
        >
          {option === "list" ? <ListIcon /> : <GridIcon />}
        </button>
      ))}
    </div>
  );
}

function Files({ items, view }: { items: FileItem[]; view: View }) {
  const [chosen, setChosen] = useState<FileKind | null>(null);
  const groups = groupByKind(items);
  // The last file of the chosen kind may be gone: then show everything again.
  const selected = groups.some((group) => group.kind === chosen) ? chosen : null;
  const shown = selected
    ? items.filter((file) => fileKind(file.name, file.content_type) === selected)
    : items;

  return (
    <>
      <StorageStrip groups={groups} selected={selected} onSelect={setChosen} />
      {view === "list" ? <FileTable items={shown} /> : <FileGrid items={shown} />}
    </>
  );
}
