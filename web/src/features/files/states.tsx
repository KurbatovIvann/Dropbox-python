import { Link } from "@tanstack/react-router";
import type { ReactNode } from "react";

import { Centered, RowsSkeleton } from "@/components/page-states";
import { Button } from "@/components/ui/button";

export function FilesSkeleton({ strip = false }: { strip?: boolean }) {
  return (
    <div role="status" aria-label="Loading files" data-testid="files-skeleton">
      {strip && (
        <div className="mb-8 h-7 animate-pulse rounded-lg bg-muted motion-reduce:animate-none md:h-11" />
      )}
      <RowsSkeleton />
    </div>
  );
}

interface NoFilesProps {
  /** Inside one, where other folders may well have files. */
  folder?: boolean;
  /** How to add the first one. */
  children?: ReactNode;
}

/** Files can be dropped anywhere on the page; the dashed frame is what tells so. */
export function NoFiles({ folder = false, children }: NoFilesProps) {
  return (
    <div
      data-testid="no-files"
      className="flex flex-1 flex-col rounded-2xl border-2 border-dashed border-input px-5"
    >
      <Centered>
        <svg aria-hidden="true" viewBox="0 0 360 220" className="mb-2 w-40 max-w-full md:w-64">
          <g transform="rotate(-9 110 90)">
            <path d="M70 24h64l26 26v110H70z" className="fill-kind-document" />
            <path d="M134 24l26 26h-26z" fill="#fff" fillOpacity=".5" />
          </g>
          <g transform="rotate(7 230 80)">
            <path d="M190 14h64l26 26v120h-90z" className="fill-kind-image" />
            <path d="M254 14l26 26h-26z" fill="#fff" fillOpacity=".5" />
          </g>
          <path
            d="M50 96a12 12 0 0 1 12-12h70l22 24h144a12 12 0 0 1 12 12v80a12 12 0 0 1-12 12H62a12 12 0 0 1-12-12z"
            className="fill-folder-back"
          />
          <path
            d="M36 134a10 10 0 0 1 10-12h268a10 10 0 0 1 10 12l-12 68a12 12 0 0 1-12 10H60a12 12 0 0 1-12-10z"
            className="fill-folder"
          />
        </svg>
        <h2 className="font-display text-2xl font-semibold tracking-tight">
          {folder ? "This folder is empty" : "No files yet"}
        </h2>
        {children}
      </Centered>
    </div>
  );
}

export function NoSuchFolder() {
  return (
    <Centered>
      <h2 className="font-display text-2xl font-semibold tracking-tight">
        This folder does not exist
      </h2>
      <p className="max-w-sm text-muted-foreground">It may be deleted, or the address is wrong.</p>
      <Button asChild className="mt-2">
        <Link to="/">Go to Files</Link>
      </Button>
    </Centered>
  );
}
