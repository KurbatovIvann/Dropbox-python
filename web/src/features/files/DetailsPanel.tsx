import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import { FolderIcon } from "@/components/FileIcon";
import { CloseIcon, DownloadIcon } from "@/components/icons";
import { PULSE } from "@/components/page-states";
import { Thumbnail } from "@/components/Thumbnail";
import { Button } from "@/components/ui/button";
import { Modal, useCloseDialog } from "@/components/ui/dialog";
import { fileKind, KIND_NAMES } from "@/lib/file-kind";
import { formatFileCount, formatSize, formatUploadedAt } from "@/lib/format";

import { isFolder, useDownload, type Item } from "./actions";
import { folderQuery } from "./queries";

interface DetailsPanelProps {
  item: Item;
  onClose: () => void;
}

/** What is known about a file or a folder: at the right side, or from the bottom on a phone. */
export function DetailsPanel({ item, onClose }: DetailsPanelProps) {
  return (
    <Modal
      aria-label={`Details of ${item.name}`}
      data-testid="details-panel"
      onClose={onClose}
      onClick={(event) => {
        // The dialog itself is clicked only outside of its content.
        if (event.target === event.currentTarget) event.currentTarget.close();
      }}
      className="m-0 backdrop:bg-black/50 max-md:inset-x-0 max-md:top-auto max-md:bottom-0 max-md:w-full max-md:max-w-none max-md:rounded-t-2xl max-md:border-0 md:inset-y-0 md:right-0 md:left-auto md:h-dvh md:max-h-none md:w-80 md:border-y-0 md:border-r-0"
    >
      <Content item={item} />
    </Modal>
  );
}

function Content({ item }: { item: Item }) {
  const parentId = item.parent_id ?? null;
  // The list may hold files from anywhere, so the folder's name can be missing here.
  const folder = useQuery({ ...folderQuery(parentId), enabled: parentId !== null });
  const place = parentId === null ? "Files" : folder.data?.breadcrumbs.at(-1)?.name;
  const facts: [string, ReactNode][] = [
    ["Kind", isFolder(item) ? "Folder" : KIND_NAMES[fileKind(item.name, item.content_type)]],
    ...(isFolder(item)
      ? [["Contains", formatFileCount(item.file_count)] as [string, ReactNode]]
      : []),
    ["Size", formatSize(item.size)],
    ["Added", formatUploadedAt(item.created_at)],
    ["Folder", place ?? (folder.isError ? "Unknown" : <PlaceSkeleton />)],
  ];
  return (
    <div className="flex min-h-full flex-col gap-4 px-6 pt-4 pb-8">
      <div className="-mr-3 flex items-center justify-between">
        <h2 className="font-semibold">Details</h2>
        <Button
          variant="ghost"
          size="icon"
          aria-label="Close"
          data-testid="details-close"
          onClick={useCloseDialog()}
        >
          <CloseIcon />
        </Button>
      </div>
      {isFolder(item) ? (
        <div className="flex h-32 items-center justify-center rounded-xl bg-secondary md:h-40">
          <FolderIcon className="size-20" />
        </div>
      ) : (
        <Thumbnail file={item} />
      )}
      <p className="font-display text-xl font-semibold tracking-tight wrap-anywhere">{item.name}</p>
      {!isFolder(item) && <Download item={item} />}
      <dl>
        {facts.map(([name, value]) => (
          <div key={name} className="flex justify-between gap-4 border-b py-2.5">
            <dt className="text-muted-foreground">{name}</dt>
            <dd className="min-w-0 text-right wrap-anywhere">{value}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

function PlaceSkeleton() {
  return (
    <span role="status" aria-label="Loading" className="block animate-appear">
      <span className={`my-1.5 block h-3 w-24 rounded-full bg-skeleton ${PULSE}`} />
    </span>
  );
}

function Download({ item }: { item: Item }) {
  const download = useDownload(item);
  const close = useCloseDialog();
  return (
    <Button
      data-testid="details-download"
      onClick={() => {
        // The notice about a failure would be behind the panel.
        close();
        download();
      }}
    >
      <DownloadIcon />
      Download
    </Button>
  );
}
