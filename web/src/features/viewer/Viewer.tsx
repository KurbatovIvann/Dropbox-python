import { useMutation } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { ChevronIcon, CloseIcon, DownloadIcon } from "@/components/icons";
import { Button } from "@/components/ui/button";
import { Modal, useCloseDialog } from "@/components/ui/dialog";
import type { FileItem } from "@/lib/api";
import { reasonOf } from "@/lib/api-error";
import { fileKind, KIND_NAMES } from "@/lib/file-kind";
import { downloadFile } from "@/lib/file-links";
import { formatSize, formatUploadedAt } from "@/lib/format";

import { Stage } from "./Stage";

interface ViewerProps {
  /** The list the file was opened from: previous and next go through it. */
  files: FileItem[];
  startId: string;
  onClose: () => void;
}

/** One file over the whole window, with its details and the way to the ones next to it. */
export function Viewer({ files, startId, onClose }: ViewerProps) {
  const [index, setIndex] = useState(() => files.findIndex((file) => file.id === startId));
  const file = files[index];
  if (!file) return null;

  const step = (by: number) => {
    if (files[index + by]) setIndex(index + by);
  };

  return (
    <Modal
      aria-label={file.name}
      data-testid="viewer"
      onClose={onClose}
      onKeyDown={(event) => {
        if (event.key === "ArrowLeft") step(-1);
        if (event.key === "ArrowRight") step(1);
      }}
      className="m-0 h-dvh max-h-none w-screen max-w-none border-0 bg-background"
    >
      <div className="flex h-full flex-col">
        <Bar file={file} position={`${String(index + 1)} of ${String(files.length)}`} />
        <div className="flex min-h-0 flex-1 max-lg:flex-col">
          <div className="relative min-h-0 min-w-0 flex-1 bg-secondary">
            {/* The key: a new file starts anew, without the last one's error. */}
            <Stage key={file.id} file={file} />
            {files.length > 1 && (
              <>
                <Step
                  label="Previous file"
                  className="left-3"
                  isEnd={index === 0}
                  onClick={() => {
                    step(-1);
                  }}
                >
                  <ChevronIcon className="rotate-90" />
                </Step>
                <Step
                  label="Next file"
                  className="right-3"
                  isEnd={index === files.length - 1}
                  onClick={() => {
                    step(1);
                  }}
                >
                  <ChevronIcon className="-rotate-90" />
                </Step>
              </>
            )}
          </div>
          <Details file={file} />
        </div>
      </div>
    </Modal>
  );
}

function Bar({ file, position }: { file: FileItem; position: string }) {
  return (
    <header className="flex items-center gap-2 border-b px-3 py-2.5 md:gap-3 md:px-5">
      <Button
        variant="ghost"
        size="icon"
        aria-label="Close"
        data-testid="viewer-close"
        onClick={useCloseDialog()}
      >
        <CloseIcon />
      </Button>
      <h2 className="min-w-0 truncate font-semibold" title={file.name}>
        {file.name}
      </h2>
      <p className="mr-auto shrink-0 text-sm text-muted-foreground max-md:hidden">{position}</p>
      <Download key={file.id} file={file} />
    </header>
  );
}

function Download({ file }: { file: FileItem }) {
  const download = useMutation({ mutationFn: () => downloadFile(file.id) });
  return (
    <div className="flex shrink-0 items-center gap-3 max-md:ml-auto">
      {download.isError && (
        <p role="alert" className="max-w-60 text-sm text-destructive max-md:max-w-32">
          {reasonOf(download.error)}
        </p>
      )}
      <Button
        data-testid="viewer-download"
        className="max-md:w-11 max-md:px-0"
        disabled={download.isPending}
        onClick={() => {
          download.mutate();
        }}
      >
        <DownloadIcon />
        <span className="max-md:sr-only">Download</span>
      </Button>
    </div>
  );
}

interface StepProps {
  label: string;
  className: string;
  /** There is nothing further. The button stays, so the focus and the arrow keys do too. */
  isEnd: boolean;
  onClick: () => void;
  children: ReactNode;
}

function Step({ label, className, isEnd, onClick, children }: StepProps) {
  return (
    <Button
      variant="outline"
      size="icon"
      aria-label={label}
      aria-disabled={isEnd}
      className={`absolute top-1/2 -translate-y-1/2 rounded-full shadow-md aria-disabled:opacity-40 ${className}`}
      onClick={onClick}
    >
      {children}
    </Button>
  );
}

function Details({ file }: { file: FileItem }) {
  const facts = [
    ["Kind", KIND_NAMES[fileKind(file.name, file.content_type)]],
    ["Size", formatSize(file.size)],
    ["Added", formatUploadedAt(file.created_at)],
  ] as const;
  return (
    <aside aria-label="Details" className="shrink-0 lg:w-72 lg:border-l lg:p-6">
      <h3 className="mb-5 font-display text-xl font-semibold max-lg:hidden">Details</h3>
      <dl className="flex justify-between gap-4 max-lg:px-5 max-lg:pt-3 max-lg:pb-5 lg:flex-col">
        {facts.map(([name, value]) => (
          <div key={name}>
            <dt className="text-sm text-muted-foreground">{name}</dt>
            <dd className="font-medium max-md:text-sm">{value}</dd>
          </div>
        ))}
      </dl>
    </aside>
  );
}
