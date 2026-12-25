import { useEffect, useState } from "react";

import { UploadIcon } from "@/components/icons";
import { useNotify } from "@/components/Notice";

import type { Picked, Uploads } from "./use-uploads";

/** Text and links can be dragged too; only files concern us. */
function hasFiles(event: DragEvent): event is DragEvent & { dataTransfer: DataTransfer } {
  return event.dataTransfer?.types.includes("Files") ?? false;
}

/** A dropped folder looks like an empty file; only its entry tells them apart. */
function readDrop(data: DataTransfer): Picked {
  const files: File[] = [];
  const folders: string[] = [];
  for (const item of Array.from(data.items)) {
    if (item.kind !== "file") continue;
    const entry = item.webkitGetAsEntry();
    const file = item.getAsFile();
    if (entry?.isDirectory) folders.push(entry.name);
    else if (file) files.push(file);
  }
  return { files, folders };
}

interface DropAreaProps {
  uploads: Uploads;
  folderName: string | null;
  /** The open folder does not exist, so there is nowhere to put the files. */
  isMissing: boolean;
}

/** Files can be dropped anywhere on the page. The hint covers it while they are over it. */
export function DropArea({ uploads, folderName, isMissing }: DropAreaProps) {
  const [over, setOver] = useState(false);
  const { start } = uploads;
  const notify = useNotify();

  useEffect(() => {
    // Entering an element fires before leaving the last one, so a leave from the element entered
    // last means the drag is gone. Counting the two would miss an element removed under the cursor.
    let entered: EventTarget | null = null;
    const listeners = new AbortController();
    const on = (
      type: "dragenter" | "dragover" | "dragleave" | "drop",
      handle: (e: DragEvent) => void,
    ) => {
      window.addEventListener(type, handle, { signal: listeners.signal });
    };
    on("dragenter", (event) => {
      if (!hasFiles(event)) return;
      entered = event.target;
      setOver(true);
    });
    on("dragover", (event) => {
      // Without this the browser opens the file instead of dropping it.
      if (hasFiles(event)) event.preventDefault();
    });
    on("dragleave", (event) => {
      if (hasFiles(event) && event.target === entered) setOver(false);
    });
    on("drop", (event) => {
      if (!hasFiles(event)) return;
      event.preventDefault();
      setOver(false);
      if (isMissing) {
        notify({ text: "Nothing was uploaded. This folder does not exist.", isError: true });
      } else {
        start(readDrop(event.dataTransfer));
      }
    });
    return () => {
      listeners.abort();
    };
  }, [start, notify, isMissing]);

  if (!over) return null;
  return (
    <div
      data-testid="drop-area"
      className="pointer-events-none fixed inset-0 z-30 flex items-center justify-center bg-background/80 p-4"
    >
      <p className="flex size-full items-center justify-center gap-3 rounded-2xl border-2 border-dashed border-foreground bg-selected/60 font-display text-2xl font-semibold">
        {isMissing ? (
          "This folder does not exist"
        ) : (
          <>
            <UploadIcon className="size-7" />
            <span className="min-w-0 truncate">Drop to add to {folderName ?? "this folder"}</span>
          </>
        )}
      </p>
    </div>
  );
}
