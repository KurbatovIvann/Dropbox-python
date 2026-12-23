import { useState, type ReactNode } from "react";

import { FileIcon, FolderIcon } from "@/components/FileIcon";
import {
  DownloadIcon,
  FilesIcon,
  InfoIcon,
  LinkIcon,
  MoreIcon,
  RenameIcon,
  TrashIcon,
} from "@/components/icons";
import { Button } from "@/components/ui/button";
import { Dialog, Modal, useCloseDialog } from "@/components/ui/dialog";
import { fileKind } from "@/lib/file-kind";
import { formatFileCount, formatSize, formatUploadedAt } from "@/lib/format";
import type { FileItem } from "@/lib/api";
import { cn } from "@/lib/utils";

import { isFolder, useChangeItem, useDownload, useTrashItem, type Item } from "./actions";
import { DetailsPanel } from "./DetailsPanel";
import { MoveForm } from "./MoveForm";
import { NameForm } from "./NameForm";

type Shown = "menu" | "details" | "rename" | "move";

/** Opens the dialog for a public link. The page puts it there: features do not know each other. */
export type ShareFile = (file: FileItem) => void;

interface ItemMenuProps {
  item: Item;
  onShare: ShareFile;
}

/** The "…" button of a row or a tile, with the dialogs behind it. */
export function ItemMenu({ item, onShare }: ItemMenuProps) {
  const [shown, setShown] = useState<Shown | null>(null);
  // Where the menu opens on a wide screen: under the button, or above it near the bottom.
  const [place, setPlace] = useState({});
  const download = useDownload(item);
  const moveToTrash = useTrashItem(item);
  // The menu reports its closing late, when it may have opened the next dialog already.
  const close = (what: Shown) => () => {
    setShown((now) => (now === what ? null : now));
  };

  return (
    <>
      <Button
        variant="ghost"
        size="icon"
        aria-label={`Actions for ${item.name}`}
        aria-haspopup="dialog"
        data-testid="item-menu"
        onClick={(event) => {
          const box = event.currentTarget.getBoundingClientRect();
          setPlace({
            "--right": `${String(document.documentElement.clientWidth - box.right)}px`,
            ...(box.bottom + MENU_HEIGHT < window.innerHeight
              ? { "--top": `${String(box.bottom + 4)}px`, "--bottom": "auto" }
              : { "--top": "auto", "--bottom": `${String(window.innerHeight - box.top + 4)}px` }),
          });
          setShown("menu");
        }}
      >
        <MoreIcon />
      </Button>
      {shown === "menu" && (
        <Modal
          aria-label={`Actions for ${item.name}`}
          onClose={close("menu")}
          onClick={(event) => {
            // The dialog itself is clicked only outside of its content.
            if (event.target === event.currentTarget) event.currentTarget.close();
          }}
          style={place}
          className="m-0 max-md:inset-x-0 max-md:top-auto max-md:bottom-0 max-md:w-full max-md:max-w-none max-md:rounded-t-2xl max-md:border-0 max-md:pb-6 max-md:backdrop:bg-black/50 md:top-(--top) md:right-(--right) md:bottom-(--bottom) md:left-auto md:w-56 md:rounded-xl md:backdrop:bg-transparent"
        >
          <Heading item={item} />
          <ul className="p-1.5">
            <Action
              icon={<InfoIcon />}
              testId="action-details"
              onChoose={() => {
                setShown("details");
              }}
            >
              Details
            </Action>
            {!isFolder(item) && (
              <Action
                icon={<DownloadIcon />}
                testId="action-download"
                onChoose={() => void download()}
              >
                Download
              </Action>
            )}
            {!isFolder(item) && (
              <Action
                icon={<LinkIcon />}
                testId="action-share"
                onChoose={() => {
                  onShare(item);
                }}
              >
                Share link
              </Action>
            )}
            <Action
              icon={<RenameIcon />}
              testId="action-rename"
              onChoose={() => {
                setShown("rename");
              }}
            >
              Rename
            </Action>
            <Action
              icon={<FilesIcon />}
              testId="action-move"
              onChoose={() => {
                setShown("move");
              }}
            >
              Move to folder
            </Action>
            <Action
              icon={<TrashIcon />}
              testId="action-trash"
              className="text-destructive"
              onChoose={() => void moveToTrash()}
            >
              Move to trash
            </Action>
          </ul>
        </Modal>
      )}
      {shown === "details" && <DetailsPanel item={item} onClose={close("details")} />}
      {shown === "rename" && (
        <Dialog title={isFolder(item) ? "Rename folder" : "Rename file"} onClose={close("rename")}>
          <Rename item={item} />
        </Dialog>
      )}
      {shown === "move" && (
        <Dialog title="Move to a folder" onClose={close("move")}>
          <MoveForm item={item} />
        </Dialog>
      )}
    </>
  );
}

/** About the menu on a wide screen, to see whether it fits under the button. */
const MENU_HEIGHT = 280;

/** On a phone the sheet covers the row, so it says what it is about. */
function Heading({ item }: { item: Item }) {
  return (
    <div className="flex items-center gap-4 border-b px-5 py-4 md:hidden">
      {isFolder(item) ? <FolderIcon /> : <FileIcon kind={fileKind(item.name, item.content_type)} />}
      <div className="min-w-0">
        <p className="truncate font-medium">{item.name}</p>
        <p className="text-sm text-muted-foreground">
          {formatSize(item.size)},{" "}
          {isFolder(item) ? formatFileCount(item.file_count) : formatUploadedAt(item.created_at)}
        </p>
      </div>
    </div>
  );
}

interface ActionProps {
  icon: ReactNode;
  testId: string;
  className?: string;
  onChoose: () => void;
  children: ReactNode;
}

function Action({ icon, testId, className, onChoose, children }: ActionProps) {
  const close = useCloseDialog();
  return (
    <li>
      <button
        type="button"
        data-testid={testId}
        className={cn(
          "flex h-12 w-full items-center gap-4 rounded-lg px-3.5 text-left font-medium outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring md:h-11 md:gap-3",
          className,
        )}
        onClick={() => {
          // First, so the "…" button has the focus when the next dialog opens and gets it back.
          close();
          onChoose();
        }}
      >
        {icon}
        {children}
      </button>
    </li>
  );
}

function Rename({ item }: { item: Item }) {
  const change = useChangeItem(item.id);
  const dot = isFolder(item) ? -1 : item.name.lastIndexOf(".");
  return (
    <NameForm
      initial={item.name}
      // Typing replaces the name and keeps the extension.
      selectTo={dot > 0 ? dot : undefined}
      action="Rename"
      save={(name) => change({ name })}
      onDone={useCloseDialog()}
    />
  );
}
