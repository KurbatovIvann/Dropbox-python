import { useCallback, useRef, useState } from "react";

import type { FileItem } from "@/lib/api";

import { uploadErrorMessage } from "./messages";
import { uploadFile } from "./upload-file";

export type UploadEntry =
  | { key: number; name: string; status: "uploading"; progress: number }
  | { key: number; name: string; status: "done" }
  | { key: number; name: string; status: "failed"; error: string };

export interface Uploads {
  entries: UploadEntry[];
  /** True while a file is on its way; one upload runs at a time. */
  busy: boolean;
  start: (file: File) => void;
  dismiss: (key: number) => void;
}

/** Upload state for the page: one file at a time, each with its own progress or error line. */
export function useUploads(onUploaded: (file: FileItem) => void): Uploads {
  const [entries, setEntries] = useState<UploadEntry[]>([]);
  const nextKey = useRef(0);
  const busy = entries.some((entry) => entry.status === "uploading");

  const update = useCallback((key: number, next: UploadEntry) => {
    setEntries((all) => all.map((entry) => (entry.key === key ? next : entry)));
  }, []);

  const start = useCallback(
    (file: File) => {
      nextKey.current += 1;
      const key = nextKey.current;
      const name = file.name;
      // Finished lines are replaced by the new upload; errors stay until dismissed.
      setEntries((all) => [
        ...all.filter((entry) => entry.status === "failed"),
        { key, name, status: "uploading", progress: 0 },
      ]);
      void uploadFile(file, (progress) => {
        update(key, { key, name, status: "uploading", progress });
      }).then(
        (uploaded) => {
          update(key, { key, name, status: "done" });
          onUploaded(uploaded);
        },
        (error: unknown) => {
          update(key, { key, name, status: "failed", error: uploadErrorMessage(error) });
        },
      );
    },
    [onUploaded, update],
  );

  const dismiss = useCallback((key: number) => {
    setEntries((all) => all.filter((entry) => entry.key !== key));
  }, []);

  return { entries, busy, start, dismiss };
}
