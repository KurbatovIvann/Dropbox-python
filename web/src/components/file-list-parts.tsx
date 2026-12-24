import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";

import type { FileItem, FolderItem } from "@/lib/api";
import { cn } from "@/lib/utils";

// What the table and the grid of files share.

/** The "…" button of an item. The features know what can be done with it. */
export type RenderMenu = (item: FileItem | FolderItem) => ReactNode;

/** Gets the file and the list it is in. */
export type OpenFile = (file: FileItem, list: FileItem[]) => void;

/** Covers the row or the tile it is in, so a click anywhere there opens the item. */
const COVER =
  "truncate outline-none after:absolute after:inset-0 after:rounded-lg focus-visible:after:ring-[3px] focus-visible:after:ring-ring";

export function FolderLink({ folder, children }: { folder: FolderItem; children?: ReactNode }) {
  return (
    <Link
      to="/folders/$folderId"
      params={{ folderId: folder.id }}
      title={folder.name}
      className={COVER}
    >
      {children ?? folder.name}
    </Link>
  );
}

export function FileButton({ onOpen, children }: { onOpen: () => void; children: ReactNode }) {
  return (
    <button
      type="button"
      aria-haspopup="dialog"
      data-testid="file-open"
      className={cn(COVER, "max-w-full cursor-pointer text-left font-medium")}
      onClick={onOpen}
    >
      {children}
    </button>
  );
}
