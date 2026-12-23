import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { FileGrid, FileTable } from "@/components/FileList";
import { GridIcon, ListIcon } from "@/components/icons";
import { Page } from "@/components/Page";
import { LoadFailed } from "@/components/page-states";
import type { FileItem } from "@/lib/api";
import { fileKind, type FileKind } from "@/lib/file-kind";
import { formatSize } from "@/lib/format";
import { readChoice, saveChoice } from "@/lib/stored-choice";

import { filesQuery } from "./queries";
import { FilesSkeleton, NoFiles } from "./states";
import { groupByKind } from "./storage-strip";
import { StorageStrip } from "./StorageStrip";

interface FilesPageProps {
  /** More buttons next to the view switch. */
  actions?: ReactNode;
}

const VIEWS = ["list", "grid"] as const;
type View = (typeof VIEWS)[number];
const VIEW_KEY = "komora-files-view";

/** `/`: the signed-in user's files, newest first (the API already sorts them). */
export function FilesPage({ actions }: FilesPageProps) {
  const files = useQuery(filesQuery);
  const [view, setView] = useState(() => readChoice<View>(VIEW_KEY, VIEWS, "list"));
  const items = files.data ?? [];
  const hasFiles = files.isSuccess && items.length > 0;

  function changeView(next: View) {
    saveChoice(VIEW_KEY, next);
    setView(next);
  }

  return (
    <Page
      title="Files"
      note={hasFiles && <Summary items={items} />}
      actions={
        <>
          {hasFiles && <ViewSwitch view={view} onChange={changeView} />}
          {actions}
        </>
      }
    >
      {files.isPending && <FilesSkeleton />}
      {files.isError && (
        <LoadFailed
          title="Could not load your files."
          name="files"
          error={files.error}
          retrying={files.isFetching}
          onRetry={() => void files.refetch()}
        />
      )}
      {files.isSuccess && !hasFiles && <NoFiles />}
      {hasFiles && <Files items={items} view={view} />}
    </Page>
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
