import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";

import type { OpenFile } from "@/components/file-list-parts";
import { FileTable } from "@/components/FileTable";
import { Page } from "@/components/Page";
import { LoadFailed } from "@/components/page-states";
import type { FileItem } from "@/lib/api";
import { formatDay } from "@/lib/format";
import { useStaying } from "@/lib/leaving";

import { ItemMenu, type ShareFile } from "./ItemMenu";
import { filesQuery } from "./queries";
import { FilesSkeleton, NoFiles } from "./states";

const MAX_RECENT = 50;
const NOTHING: FileItem[] = [];

interface RecentPageProps {
  onOpen: OpenFile;
  onShare: ShareFile;
  /** For a person without files: how to add some. */
  uploadHere?: ReactNode;
}

/** `/recent`: the newest files, grouped by the day they were added. */
export function RecentPage({ onOpen, onShare, uploadHere }: RecentPageProps) {
  const files = useQuery(filesQuery);
  const all = useStaying(files.data ?? NOTHING);
  const recent = all.slice(0, MAX_RECENT);
  return (
    <Page title="Recent">
      {files.isPending && <FilesSkeleton />}
      {files.isError && (
        <LoadFailed
          title="Could not load your files."
          name="files"
          error={files.error}
          retrying={files.isFetching}
          onRetry={() => void files.refetch()}
        />
      )}
      {files.isSuccess && all.length === 0 && <NoFiles>{uploadHere}</NoFiles>}
      {files.isSuccess &&
        groupByDay(recent).map(({ day, items }) => (
          <section key={day} aria-label={day} data-testid="recent-day">
            <h2 className="border-b pb-2 font-semibold">{day}</h2>
            <FileTable
              items={items}
              menu={(item) => <ItemMenu item={item} onShare={onShare} />}
              onOpen={(file) => {
                onOpen(file, recent);
              }}
              hideHead
            />
          </section>
        ))}
    </Page>
  );
}

/** The files come newest first, so each day is one run of them. */
function groupByDay(files: FileItem[]): { day: string; items: FileItem[] }[] {
  const groups: { day: string; items: FileItem[] }[] = [];
  for (const file of files) {
    const day = formatDay(file.created_at);
    const last = groups.at(-1);
    if (last?.day === day) last.items.push(file);
    else groups.push({ day, items: [file] });
  }
  return groups;
}
