import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, type FileItem } from "@/lib/api";

import { uploadErrorMessage } from "./messages";
import { uploadFile } from "./upload-file";

/** Where an upload goes: `id` null is the top level, `name` null is not known yet. */
export interface Destination {
  id: string | null;
  name: string | null;
}

export type UploadEntry = { key: number; name: string; to: Destination } & (
  | { status: "waiting" }
  | { status: "uploading"; progress: number }
  | { status: "done" }
  | { status: "failed"; error: string }
);
type UploadState = UploadEntry extends infer Entry
  ? Entry extends UploadEntry
    ? Omit<Entry, "key" | "name" | "to">
    : never
  : never;

/** What the person picked or dropped. A dropped folder has no bytes to send. */
export interface Picked {
  files: File[];
  folders?: string[];
}

export interface Uploads {
  entries: UploadEntry[];
  start: (picked: Picked) => void;
  /** Take a line away. An upload that waits or runs stops. */
  dismiss: (key: number) => void;
  /** Take every finished or failed line away. */
  clear: () => void;
}

export function isActive(entry: UploadEntry): boolean {
  return entry.status === "waiting" || entry.status === "uploading";
}

/**
 * A queue of uploads: one at a time, in the order they were picked, so a slow connection is not
 * split between them. One that fails or is cancelled does not stop the rest. Each goes to the folder
 * that was open when it was picked.
 */
export function useUploads(
  onUploaded: (file: FileItem) => void,
  { id: parentId, name: folderName }: Destination,
): Uploads {
  const [entries, setEntries] = useState<UploadEntry[]>([]);
  const nextKey = useRef(0);
  const queue = useRef<{ key: number; file: File; parentId: string | null }[]>([]);
  const running = useRef<{ key: number; controller: AbortController } | null>(null);

  const update = useCallback((key: number, state: UploadState) => {
    setEntries((all) =>
      all.map((entry) =>
        entry.key === key ? { key, name: entry.name, to: entry.to, ...state } : entry,
      ),
    );
  }, []);

  const runQueue = useCallback(async () => {
    if (running.current) return;
    for (let next = queue.current.shift(); next; next = queue.current.shift()) {
      const { key, file, parentId } = next;
      const controller = new AbortController();
      running.current = { key, controller };
      update(key, { status: "uploading", progress: 0 });
      try {
        const uploaded = await uploadFile(file, {
          parentId,
          signal: controller.signal,
          onProgress: (progress) => {
            update(key, { status: "uploading", progress });
          },
        });
        update(key, { status: "done" });
        onUploaded(uploaded);
      } catch (error) {
        // A cancelled upload has no line any more, so this changes nothing for it.
        const failed = { status: "failed", error: uploadErrorMessage(error) } as const;
        update(key, failed);
        // Too many for this hour: the rest would only be refused one by one.
        if (error instanceof ApiError && error.status === 429) {
          for (const waiting of queue.current.splice(0)) update(waiting.key, failed);
        }
      }
      running.current = null;
    }
  }, [onUploaded, update]);

  const start = useCallback(
    ({ files, folders = [] }: Picked) => {
      const waiting = files.map((file) => ({ key: ++nextKey.current, file, parentId }));
      const refused = folders.map((name) => ({ key: ++nextKey.current, name }));
      const to = { id: parentId, name: folderName };
      queue.current.push(...waiting);
      // Finished lines make room for the new ones; errors stay until dismissed.
      setEntries((all) => [
        ...all.filter((entry) => entry.status !== "done"),
        ...waiting.map(({ key, file }) => ({
          key,
          name: file.name,
          to,
          status: "waiting" as const,
        })),
        ...refused.map((folder) => ({
          ...folder,
          to,
          status: "failed" as const,
          error: "Folders cannot be uploaded. Open it and pick the files inside.",
        })),
      ]);
      void runQueue();
    },
    [parentId, folderName, runQueue],
  );

  const dismiss = useCallback((key: number) => {
    queue.current = queue.current.filter((item) => item.key !== key);
    if (running.current?.key === key) running.current.controller.abort();
    setEntries((all) => all.filter((entry) => entry.key !== key));
  }, []);

  const clear = useCallback(() => {
    setEntries((all) => all.filter(isActive));
  }, []);

  // Signing out takes the queue away: nothing may go on under the next account.
  useEffect(
    () => () => {
      queue.current = [];
      running.current?.controller.abort();
    },
    [],
  );

  return { entries, start, dismiss, clear };
}
