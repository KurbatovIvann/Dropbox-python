import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { FileIcon } from "@/components/FileIcon";
import { Button } from "@/components/ui/button";
import { Spinner } from "@/components/ui/spinner";
import type { FileItem } from "@/lib/api";
import { reasonOf } from "@/lib/api-error";
import { fileKind, previewKind } from "@/lib/file-kind";
import { previewQuery } from "@/lib/file-links";

/** Phones and tablets show at most the first page of a PDF inside another page. */
const showsPdfInPage = () =>
  navigator.pdfViewerEnabled && !window.matchMedia("(pointer: coarse)").matches;

/** The file itself, or why it is not there. Download is always in the bar above. */
export function Stage({ file }: { file: FileItem }) {
  const kind = previewKind(file.name, file.content_type);
  const opensApart = kind === "pdf" && !showsPdfInPage();
  const link = useQuery({
    ...previewQuery(file.id),
    enabled: kind !== null,
    // The "Open" button may be pressed much later, so its link is renewed before it expires.
    ...(opensApart && { refetchInterval: 3.5 * 60_000, refetchOnWindowFocus: true }),
  });
  // A link kept from the last time may have expired: wait for the new one.
  const url = link.isStale && link.isFetching ? undefined : link.data;
  const [state, setState] = useState<"loading" | "shown" | "broken">("loading");
  const onLoad = () => {
    setState("shown");
  };

  if (kind === null) {
    return <Instead file={file}>There is no preview for this kind of file.</Instead>;
  }
  if (link.isError) return <Instead file={file}>{reasonOf(link.error)}</Instead>;
  if (state === "broken") return <Instead file={file}>This file could not be shown.</Instead>;
  if (opensApart && url) {
    return (
      <Instead file={file}>
        <Button asChild>
          <a href={url} target="_blank" rel="noreferrer" data-testid="viewer-open">
            Open
          </a>
        </Button>
      </Instead>
    );
  }
  return (
    <>
      {state === "loading" && (
        <div
          role="status"
          aria-label="Loading the file"
          className="absolute inset-0 m-auto size-9 animate-appear"
        >
          <Spinner className="size-9" />
        </div>
      )}
      {url && kind === "image" && (
        <img
          src={url}
          alt={file.name}
          className="absolute inset-0 size-full object-contain md:p-6"
          onLoad={onLoad}
          onError={() => {
            setState("broken");
          }}
        />
      )}
      {url && kind === "pdf" && (
        <iframe
          src={url}
          title={file.name}
          data-testid="viewer-pdf"
          className="absolute inset-0 size-full"
          onLoad={onLoad}
        />
      )}
    </>
  );
}

function Instead({ file, children }: { file: FileItem; children: ReactNode }) {
  return (
    <div className="flex h-full flex-col items-center justify-center gap-4 px-16 text-center">
      <FileIcon kind={fileKind(file.name, file.content_type)} className="size-20" />
      <div className="max-w-sm text-muted-foreground">{children}</div>
    </div>
  );
}
