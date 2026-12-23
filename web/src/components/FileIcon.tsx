import type { ReactNode } from "react";

import type { FileKind } from "@/lib/file-kind";
import { cn } from "@/lib/utils";

const FILL: Record<FileKind, string> = {
  image: "fill-kind-image",
  document: "fill-kind-document",
  sheet: "fill-kind-sheet",
  video: "fill-kind-video",
  audio: "fill-kind-audio",
  archive: "fill-kind-archive",
  other: "fill-kind-other",
};

const GLYPH: Record<FileKind, ReactNode> = {
  image: (
    <g fill="#fff">
      <path d="M8 27l5.5-7 4 4.5 2.5-3 4.5 5.5z" />
      <circle cx="21" cy="17" r="2" />
    </g>
  ),
  document: <path d="M9 17h14M9 21.5h14M9 26h8" stroke="#fff" strokeWidth="2" />,
  sheet: (
    <path d="M9 16.5h14v11H9zM9 22h14M14 16.5v11" stroke="#fff" strokeWidth="1.8" fill="none" />
  ),
  video: <path d="M12.5 16.5l9 5.5-9 5.5z" fill="#fff" />,
  audio: <path d="M9 20v4M12.5 17v10M16 19v6M19.5 16v12M23 20v4" stroke="#fff" strokeWidth="2" />,
  archive: (
    <>
      <path d="M16 6v3M16 12v3M16 18v3" stroke="#fff" strokeWidth="2.4" />
      <rect x="13" y="23" width="6" height="5" rx="1" fill="#fff" />
    </>
  ),
  other: null,
};

/** A sheet in the colour of its kind. Decorative: the file name next to it carries the meaning. */
export function FileIcon({ kind, className }: { kind: FileKind; className?: string }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 32 36" className={cn("size-9 shrink-0", className)}>
      <path
        d="M4 5a3 3 0 0 1 3-3h13l8 8v21a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3z"
        className={FILL[kind]}
      />
      <path d="M20 2l8 8h-5a3 3 0 0 1-3-3z" fill="#fff" fillOpacity=".45" />
      {GLYPH[kind]}
    </svg>
  );
}

export function FolderIcon({ className }: { className?: string }) {
  return (
    <svg aria-hidden="true" viewBox="0 0 32 36" className={cn("size-9 shrink-0", className)}>
      <path
        d="M2 10a3 3 0 0 1 3-3h7l3 4h12a3 3 0 0 1 3 3v13a3 3 0 0 1-3 3H5a3 3 0 0 1-3-3z"
        className="fill-folder-back"
      />
      <path d="M2 16h28v11a3 3 0 0 1-3 3H5a3 3 0 0 1-3-3z" className="fill-folder" />
    </svg>
  );
}
