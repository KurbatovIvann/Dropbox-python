import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import type { OpenFile } from "@/components/file-list-parts";
import { FileGrid } from "@/components/FileGrid";
import { FileTable } from "@/components/FileTable";
import { GridIcon, ListIcon } from "@/components/icons";
import { Page } from "@/components/Page";
import { LoadFailed } from "@/components/page-states";
import { ApiError } from "@/lib/api";
import { fileKind, type FileKind } from "@/lib/file-kind";
import { formatFileCount, formatSize } from "@/lib/format";
import { useStaying } from "@/lib/leaving";
import { meQuery, type Me } from "@/lib/me";
import { readChoice, saveChoice } from "@/lib/stored-choice";

import { Breadcrumbs } from "./Breadcrumbs";
import { ItemMenu, type ShareFile } from "./ItemMenu";
import { NewFolder } from "./NewFolder";
import { filesQuery, folderQuery, useBreadcrumbs, type FolderContents } from "./queries";
import { FilesSkeleton, NoFiles, NoSuchFolder, StripSkeleton } from "./states";
import { groupByKind, sizeOf } from "./storage-strip";
import { StorageStrip } from "./StorageStrip";

const VIEWS = ["list", "grid"] as const;
type View = (typeof VIEWS)[number];
const VIEW_KEY = "komora-files-view";

const NOTHING: Pick<FolderContents, "folders" | "files"> = { folders: [], files: [] };

interface FilesPageProps {
  folderId?: string | null;
  onOpen: OpenFile;
  onShare: ShareFile;
  /** The upload button of the header. The route puts it there: features do not know each other. */
  upload?: ReactNode;
  /** For a folder without files: how to add some. */
  uploadHere?: ReactNode;
}

/** `/` (`folderId` null) and `/folders/<id>`: folders by name, then files, newest first. */
export function FilesPage({
  folderId = null,
  onOpen,
  onShare,
  upload,
  uploadHere,
}: FilesPageProps) {
  const isTop = folderId === null;
  const folder = useQuery(folderQuery(folderId));
  // Every file, for the storage strip at the top level.
  const all = useQuery({ ...filesQuery, enabled: isTop });
  const everyFile = useStaying(isTop ? (all.data ?? NOTHING.files) : NOTHING.files);
  // Without an answer about the space the page shows only what the files take.
  const me = useQuery({ ...meQuery, enabled: isTop }).data;
  const space = isTop ? (me ?? null) : null;
  const [view, setView] = useState(() => readChoice<View>(VIEW_KEY, VIEWS, "list"));

  const folders = useStaying(folder.data?.folders ?? NOTHING.folders);
  const files = useStaying(folder.data?.files ?? NOTHING.files);
  const contents = folder.data && { ...folder.data, folders, files };
  const breadcrumbs = useBreadcrumbs(folderId);
  const hasItems = contents !== undefined && contents.folders.length + contents.files.length > 0;
  // 422: the address holds something that is not even an id.
  const isUnknown =
    !isTop && folder.error instanceof ApiError && [404, 422].includes(folder.error.status);

  const isEmpty = contents !== undefined && !hasItems;

  function changeView(next: View) {
    saveChoice(VIEW_KEY, next);
    setView(next);
  }

  return (
    <Page
      title={isTop ? "Files" : (breadcrumbs?.at(-1)?.name ?? "Folder")}
      isTitlePending={folder.isPending && !breadcrumbs}
      above={!isTop && !isUnknown && <Breadcrumbs crumbs={breadcrumbs ?? []} />}
      note={hasItems && <Summary contents={contents} space={space} />}
      actions={
        (contents ?? folder.isPending) && (
          <>
            {hasItems && <ViewSwitch view={view} onChange={changeView} />}
            <NewFolder parentId={folderId} />
            {/* On a phone the button in the empty folder is enough: the floating one would cover it. */}
            <div className={isEmpty ? "max-md:hidden" : "contents"}>{upload}</div>
          </>
        )
      }
    >
      {folder.isPending && <FilesSkeleton strip={isTop} grid={view === "grid"} />}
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
      {isEmpty && <NoFiles folder={!isTop}>{uploadHere}</NoFiles>}
      {hasItems && (
        <Contents
          contents={contents}
          all={everyFile}
          isStripPending={isTop && all.isPending}
          space={space}
          view={view}
          onOpen={onOpen}
          onShare={onShare}
        />
      )}
    </Page>
  );
}

/** Everything in here, subfolders included; at the top level, how much of the space is taken. */
function Summary({
  contents: { folders, files },
  space,
}: {
  contents: FolderContents;
  space: Me | null;
}) {
  const count = folders.reduce((sum, folder) => sum + folder.file_count, files.length);
  const size = [...folders, ...files].reduce((sum, item) => sum + item.size, 0);
  return (
    <p className="text-muted-foreground tabular-nums" data-testid="files-summary">
      {formatFileCount(count)},{" "}
      {space
        ? `${formatSize(space.used_bytes)} of ${formatSize(space.quota_bytes)}`
        : formatSize(size)}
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
  isStripPending: boolean;
  space: Me | null;
  view: View;
  onOpen: OpenFile;
  onShare: ShareFile;
}

function Contents({ contents, all, isStripPending, space, view, onOpen, onShare }: ContentsProps) {
  const [chosen, setChosen] = useState<FileKind | null>(null);
  const size = sizeOf(all);
  const groups = groupByKind(all, Math.max(size, space?.quota_bytes ?? 0));
  // The last file of the chosen kind may be gone: then show everything again.
  const selected = groups.some((group) => group.kind === chosen) ? chosen : null;
  // A kind stands for all its files, as its size in the strip does, not only for those up here.
  const shown = selected
    ? { folders: [], items: all.filter((f) => fileKind(f.name, f.content_type) === selected) }
    : { folders: contents.folders, items: contents.files };

  return (
    <>
      {/* Without an answer about all files the page still works, just without the strip. */}
      {isStripPending && <StripSkeleton />}
      {groups.length > 0 && (
        <StorageStrip
          groups={groups}
          trash={space ? space.used_bytes - size : 0}
          free={space ? space.quota_bytes - space.used_bytes - space.reserved_bytes : 0}
          selected={selected}
          onSelect={setChosen}
        />
      )}
      {view === "list" ? (
        <FileTable
          {...shown}
          menu={(item) => <ItemMenu item={item} onShare={onShare} />}
          onOpen={onOpen}
        />
      ) : (
        <FileGrid
          {...shown}
          menu={(item) => <ItemMenu item={item} onShare={onShare} />}
          onOpen={onOpen}
        />
      )}
    </>
  );
}
