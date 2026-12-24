import { FolderIcon } from "@/components/FileIcon";
import { Thumbnail } from "@/components/Thumbnail";
import type { FileItem, FolderItem } from "@/lib/api";
import { formatFileCount, formatSize, formatUploadedAt } from "@/lib/format";

import { FileButton, FolderLink, type OpenFile, type RenderMenu } from "./file-list-parts";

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
