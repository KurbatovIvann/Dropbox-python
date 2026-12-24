import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";

import { FileIcon, FolderIcon } from "@/components/FileIcon";
import { Thumbnail } from "@/components/Thumbnail";
import type { FileItem, FolderItem } from "@/lib/api";
import { fileKind } from "@/lib/file-kind";
import { formatFileCount, formatSize, formatUploadedAt } from "@/lib/format";
import { cn } from "@/lib/utils";

const ROW =
  "relative border-b hover:bg-accent max-xl:flex max-xl:flex-wrap max-xl:gap-x-2.5 max-xl:py-2.5 max-xl:pr-7 max-xl:pl-12 xl:h-14";
/** Above the link or button that covers the row. */
const MENU_CELL =
  "z-1 max-xl:absolute max-xl:top-2 max-xl:-right-3 xl:relative xl:pl-2 xl:text-right";

/** Covers the row or the tile it is in, so a click anywhere there opens the item. */
const COVER =
  "truncate outline-none after:absolute after:inset-0 after:rounded-lg focus-visible:after:ring-[3px] focus-visible:after:ring-ring";

function FolderLink({ folder }: { folder: FolderItem }) {
  return (
    <Link
      to="/folders/$folderId"
      params={{ folderId: folder.id }}
      title={folder.name}
      className={COVER}
    >
      {folder.name}
    </Link>
  );
}

/** The "…" button of an item. The features know what can be done with it. */
export type RenderMenu = (item: FileItem | FolderItem) => ReactNode;

function FileButton({ onOpen, children }: { onOpen: () => void; children: ReactNode }) {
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

/** Gets the file and the list it is in. */
export type OpenFile = (file: FileItem, list: FileItem[]) => void;

interface FileTableProps {
  /** Come first. */
  folders?: FolderItem[];
  items: (FileItem & { folder?: { name: string } | null })[];
  menu: RenderMenu;
  onOpen: OpenFile;
  /** For a table under its own heading: the column names stay for screen readers only. */
  hideHead?: boolean;
  /** For search results: marks this text in the names and says which folder a file is in. */
  foundText?: string;
}

/**
 * One table for both widths: without room for columns, the size and the date drop under the name.
 * That is up to `xl`, because the sidebar takes its share from `md` on.
 */
export function FileTable({
  folders = [],
  items,
  menu,
  onOpen,
  hideHead,
  foundText,
}: FileTableProps) {
  return (
    <table className="w-full table-fixed max-xl:block" data-testid="files-table">
      <colgroup className="max-xl:hidden">
        <col />
        {foundText && <col className="w-44" />}
        <col className="w-28" />
        <col className="w-60" />
        <col className="w-13" />
      </colgroup>
      <thead
        className={cn(
          "border-b text-left text-sm text-muted-foreground max-xl:sr-only",
          hideHead && "sr-only",
        )}
      >
        <tr>
          <th scope="col" className="h-9 px-2 font-medium">
            Name
          </th>
          {foundText && (
            <th scope="col" className="px-2 font-medium">
              In
            </th>
          )}
          <th scope="col" className="px-2 text-right font-medium">
            Size
          </th>
          <th scope="col" className="px-2 text-right font-medium">
            Added
          </th>
          <th scope="col">
            <span className="sr-only">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody className="max-xl:block">
        {folders.map((folder) => (
          <tr key={folder.id} data-testid="folder-row" className={ROW}>
            <td className="font-medium max-xl:w-full xl:px-2">
              <div className="flex items-center gap-3.5">
                <FolderIcon className="max-xl:absolute max-xl:top-3.5 max-xl:left-0" />
                <FolderLink folder={folder} />
                <span className="shrink-0 text-sm font-normal text-muted-foreground max-xl:hidden">
                  {formatFileCount(folder.file_count)}
                </span>
              </div>
            </td>
            <td className="text-muted-foreground tabular-nums max-xl:text-sm xl:px-2 xl:text-right">
              {formatSize(folder.size)}
            </td>
            <td className="text-muted-foreground max-xl:text-sm xl:px-2 xl:text-right">
              <span className="xl:hidden">{formatFileCount(folder.file_count)}</span>
              <time dateTime={folder.created_at} className="max-xl:hidden">
                {formatUploadedAt(folder.created_at)}
              </time>
            </td>
            <td className={MENU_CELL}>{menu(folder)}</td>
          </tr>
        ))}
        {items.map((file) => (
          <tr key={file.id} data-testid="file-row" className={ROW}>
            <td className="font-medium max-xl:w-full xl:px-2" title={file.name}>
              <div className="flex items-center gap-3.5">
                <FileIcon
                  kind={fileKind(file.name, file.content_type)}
                  className="max-xl:absolute max-xl:top-3.5 max-xl:left-0"
                />
                <FileButton
                  onOpen={() => {
                    onOpen(file, items);
                  }}
                >
                  {foundText ? <Marked name={file.name} text={foundText} /> : file.name}
                </FileButton>
              </div>
            </td>
            {foundText && (
              <td className="truncate text-muted-foreground max-xl:order-last max-xl:text-sm xl:px-2">
                <span className="xl:hidden">In </span>
                {file.folder?.name ?? "Files"}
              </td>
            )}
            <td className="text-muted-foreground tabular-nums max-xl:text-sm xl:px-2 xl:text-right">
              {formatSize(file.size)}
            </td>
            <td className="text-muted-foreground max-xl:text-sm xl:px-2 xl:text-right">
              <time dateTime={file.created_at}>{formatUploadedAt(file.created_at)}</time>
            </td>
            <td className={MENU_CELL}>{menu(file)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export const GRID =
  "grid grid-cols-2 gap-x-4 gap-y-6 md:grid-cols-[repeat(auto-fill,minmax(10rem,1fr))] md:gap-x-5 lg:grid-cols-[repeat(auto-fill,minmax(13rem,1fr))]";

const TILE_NAME = "mt-2.5 truncate pr-11 font-medium";
const TILE_MENU = "absolute -right-1.5 bottom-0 z-1";

interface FileGridProps {
  menu: RenderMenu;
  onOpen: OpenFile;
  folders: FolderItem[];
  items: FileItem[];
}

export function FileGrid({ folders, items, menu, onOpen }: FileGridProps) {
  return (
    <ul data-testid="files-grid" className={GRID}>
      {folders.map((folder) => (
        <li key={folder.id} data-testid="folder-tile" className="relative min-w-0">
          <div className="flex h-32 items-center justify-center rounded-xl bg-secondary md:h-40">
            <FolderIcon className="size-20" />
          </div>
          <p className={TILE_NAME}>
            <FolderLink folder={folder} />
          </p>
          <p className="truncate pr-11 text-sm text-muted-foreground">
            {formatFileCount(folder.file_count)}, {formatSize(folder.size)}
          </p>
          <div className={TILE_MENU}>{menu(folder)}</div>
        </li>
      ))}
      {items.map((file) => (
        <li key={file.id} data-testid="file-tile" className="relative min-w-0">
          <Thumbnail file={file} />
          <p className={TILE_NAME} title={file.name}>
            <FileButton
              onOpen={() => {
                onOpen(file, items);
              }}
            >
              {file.name}
            </FileButton>
          </p>
          <p className="truncate pr-11 text-sm text-muted-foreground">
            {formatSize(file.size)},{" "}
            <time dateTime={file.created_at}>{formatUploadedAt(file.created_at)}</time>
          </p>
          <div className={TILE_MENU}>{menu(file)}</div>
        </li>
      ))}
    </ul>
  );
}

/** The name with every occurrence of `text` marked, as the server matches it: case-blind, NFC. */
function Marked({ name, text }: { name: string; text: string }) {
  const literal = text.normalize("NFC").replace(/[\\^$.*+?()[\]{}|/]/g, "\\$&");
  // A group in the pattern keeps the matches, at the odd places.
  return name
    .normalize("NFC")
    .split(new RegExp(`(${literal})`, "giu"))
    .map((part, index) =>
      index % 2 === 1 ? (
        <mark key={index} className="rounded-[3px] bg-selected text-inherit">
          {part}
        </mark>
      ) : (
        part
      ),
    );
}
