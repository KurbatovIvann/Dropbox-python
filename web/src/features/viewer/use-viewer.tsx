import { useCallback, useState, type ReactNode } from "react";

import type { FileItem } from "@/lib/api";

import { Viewer } from "./Viewer";

/** For a page with files: hand `open` to its list and render `viewer` next to it. */
export function useViewer(): {
  open: (file: FileItem, list: FileItem[]) => void;
  viewer: ReactNode;
} {
  const [opened, setOpened] = useState<{ startId: string; files: FileItem[] } | null>(null);
  const open = useCallback((file: FileItem, files: FileItem[]) => {
    setOpened({ startId: file.id, files });
  }, []);
  return {
    open,
    viewer: opened && (
      <Viewer
        {...opened}
        onClose={() => {
          setOpened(null);
        }}
      />
    ),
  };
}
