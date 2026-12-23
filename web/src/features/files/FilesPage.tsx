import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { FileGrid, FileTable } from "@/components/FileList";
import { GridIcon, ListIcon } from "@/components/icons";
import { Page } from "@/components/Page";
import { LoadFailed } from "@/components/page-states";
import { ApiError } from "@/lib/api";
import { fileKind, type FileKind } from "@/lib/file-kind";
import { formatFileCount, formatSize } from "@/lib/format";
import { readChoice, saveChoice } from "@/lib/stored-choice";

import { Breadcrumbs } from "./Breadcrumbs";
import { ItemMenu } from "./ItemMenu";
import { NewFolder } from "./NewFolder";
import { filesQuery, folderQuery, type FolderContents } from "./queries";
import { FilesSkeleton, NoFiles, NoSuchFolder } from "./states";
import { groupByKind } from "./storage-strip";
import { StorageStrip } from "./StorageStrip";

const VIEWS = ["list", "grid"] as const;
type View = (typeof VIEWS)[number];
const VIEW_KEY = "komora-files-view";

/** `/` (`folderId` null) and `/folders/<id>`: folders by name, then files, newest first. */
export function FilesPage({ folderId = null }: { folderId?: string | null }) {
  const isTop = folderId === null;
  const folder = useQuery(folderQuery(folderId));
  // Every file, for the storage strip at the top level.
  const all = useQuery({ ...filesQuery, enabled: isTop });
  const [view, setView] = useState(() => readChoice<View>(VIEW_KEY, VIEWS, "list"));

  const contents = folder.data;
  const hasItems = contents !== undefined && contents.folders.length + contents.files.length > 0;
  // 422: the address holds something that is not even an id.
  const isUnknown =
    !isTop && folder.error instanceof ApiError && [404, 422].includes(folder.error.status);
  // Without an answer about all files the page still works, just without the strip.
  const isLoading = folder.isPending || (isTop && folder.isSuccess && all.isPending);

  function changeView(next: View) {
    saveChoice(VIEW_KEY, next);
    setView(next);
  }

  return (
    <Page
      title={isTop ? "Files" : (contents?.breadcrumbs.at(-1)?.name ?? "Folder")}
      above={!isTop && contents && <Breadcrumbs crumbs={contents.breadcrumbs} />}
      note={hasItems && <Summary contents={contents} />}
      actions={
        contents && (
          <>
            <NewFolder parentId={folderId} />
            {hasItems && <ViewSwitch view={view} onChange={changeView} />}
          </>
        )
      }
    >
      {isLoading && <FilesSkeleton strip={isTop} />}
      {isUnknown && <NoSuchFolder />}
      {folder.isError && !isUnknown && (
        <LoadFailed
          title="Could not load your files."
          name="files"
          error={folder.error}
          retrying={folder.isFetching}
          onRetry={() => {
            void folder.refetch();
            if (all.isError) void all.refetch();
          }}
        />
      )}
      {contents && !isLoading && !hasItems && <NoFiles folder={!isTop} />}
      {hasItems && !isLoading && (
        <Contents contents={contents} all={isTop ? (all.data ?? []) : []} view={view} />
      )}
    </Page>
  );
}

/** Everything in here, subfolders included. */
function Summary({ contents: { folders, files } }: { contents: FolderContents }) {
  const count = folders.reduce((sum, folder) => sum + folder.file_count, files.length);
  const size = [...folders, ...files].reduce((sum, item) => sum + item.size, 0);
  return (
    <p className="text-muted-foreground tabular-nums" data-testid="files-summary">
      {formatFileCount(count)}, {formatSize(size)}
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

interface ContentsProps {
  contents: FolderContents;
  /** The files the strip shows, from every folder; none means no strip. */
  all: FolderContents["files"];
  view: View;
}

function Contents({ contents, all, view }: ContentsProps) {
  const [chosen, setChosen] = useState<FileKind | null>(null);
  const groups = groupByKind(all);
  // The last file of the chosen kind may be gone: then show everything again.
  const selected = groups.some((group) => group.kind === chosen) ? chosen : null;
  // A kind stands for all its files, as its size in the strip does, not only for those up here.
  const shown = selected
    ? { folders: [], items: all.filter((f) => fileKind(f.name, f.content_type) === selected) }
    : { folders: contents.folders, items: contents.files };

  return (
    <>
      {groups.length > 0 && (
        <StorageStrip groups={groups} selected={selected} onSelect={setChosen} />
      )}
      {view === "list" ? (
        <FileTable {...shown} menu={(item) => <ItemMenu item={item} />} />
      ) : (
        <FileGrid {...shown} menu={(item) => <ItemMenu item={item} />} />
      )}
    </>
  );
}
