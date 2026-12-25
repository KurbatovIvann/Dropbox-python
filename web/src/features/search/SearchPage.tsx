import { useInfiniteQuery } from "@tanstack/react-query";
import { useState } from "react";

import type { OpenFile, RenderMenu } from "@/components/file-list-parts";
import { FileTable } from "@/components/FileTable";
import { Page } from "@/components/Page";
import { Centered, Loading, LoadFailed, RowsSkeleton } from "@/components/page-states";
import { Button } from "@/components/ui/button";
import { reasonOf } from "@/lib/api-error";
import { FILE_KINDS, fileKind, KIND_LABELS, type FileKind } from "@/lib/file-kind";
import { useStaying } from "@/lib/leaving";
import { cn } from "@/lib/utils";

import { MIN_LENGTH, searchQuery, type FoundFile, type FoundFolder } from "./queries";

interface SearchPageProps {
  text: string;
  /** What can be done with an item comes from outside: features do not know each other. */
  menu: RenderMenu;
  onOpen: OpenFile;
  onClear: () => void;
}

/** `/search?q=`: the files and folders, wherever they are, with every word of `text` in the name. */
export function SearchPage({ text, menu, onOpen, onClear }: SearchPageProps) {
  const search = useInfiniteQuery(searchQuery(text));

  if (text.length < MIN_LENGTH) {
    return (
      <Page title="Search">
        <p className="text-muted-foreground">Type at least {MIN_LENGTH} characters of a name.</p>
      </Page>
    );
  }

  const { folders, files, total } = search.data ?? { folders: [], files: [], total: 0 };
  // Old results may stay while new ones load, but an old "nothing" says nothing about the new text.
  const loading = search.isPending || (search.isPlaceholderData && total === 0);
  // The results stay when the next page fails. Its message belongs at the end of the list, where the
  // person pressed the button.
  const moreFailed = search.isFetchNextPageError;
  return (
    <Page
      title="Results"
      note={
        <p
          role="status"
          className="min-w-0 truncate text-muted-foreground"
          data-testid="search-note"
        >
          {search.isSuccess && !search.isPlaceholderData && (
            <>
              {total} {total === 1 ? "match" : "matches"} for {text}
              <span>, in all folders</span>
            </>
          )}
        </p>
      }
    >
      {loading && (
        <Loading label="Searching" name="search">
          <RowsSkeleton />
        </Loading>
      )}
      {search.isError && !moreFailed && (
        <LoadFailed
          title="Could not search your files."
          name="search"
          error={search.error}
          retrying={search.isFetching}
          onRetry={() => void search.refetch()}
        />
      )}
      {search.isSuccess && !loading && total === 0 && (
        <Centered>
          <h2 className="max-w-full font-display text-2xl font-semibold tracking-tight wrap-anywhere">
            Nothing is called “{text}”
          </h2>
          <p className="max-w-sm text-muted-foreground">
            Search looks at the names of files and folders, in all folders. Try a shorter part of
            the name.
          </p>
          <Button variant="outline" className="mt-2" data-testid="search-clear" onClick={onClear}>
            Clear search
          </Button>
        </Centered>
      )}
      {total > 0 && (
        <Results folders={folders} files={files} text={text} menu={menu} onOpen={onOpen} />
      )}
      {moreFailed && (
        // Small, unlike LoadFailed: all of it has to fit where the button was on the screen.
        <div
          role="alert"
          data-testid="search-more-error"
          className="flex flex-wrap items-center justify-center gap-x-4 gap-y-2 pt-4 text-center"
        >
          <p className="text-destructive">Could not load more results. {reasonOf(search.error)}</p>
          <Button
            data-testid="search-more-retry"
            pending={search.isFetchingNextPage}
            onClick={() => void search.fetchNextPage()}
          >
            Retry
          </Button>
        </div>
      )}
      {search.hasNextPage && !search.isPlaceholderData && (
        <div className="flex flex-wrap items-center justify-center gap-x-4 gap-y-2 py-4">
          <p className="text-muted-foreground">
            Showing {folders.length + files.length} of {total}
          </p>
          <Button
            variant="outline"
            data-testid="search-more"
            disabled={search.isFetching}
            pending={search.isFetchingNextPage && !moreFailed}
            onClick={() => void search.fetchNextPage()}
          >
            Show more
          </Button>
        </div>
      )}
    </Page>
  );
}

interface ResultsProps {
  folders: FoundFolder[];
  files: FoundFile[];
  text: string;
  menu: RenderMenu;
  onOpen: OpenFile;
}

function Results({ text, menu, onOpen, ...found }: ResultsProps) {
  const folders = useStaying(found.folders);
  const files = useStaying(found.files);
  const [chosen, setChosen] = useState<FileKind | null>(null);
  const kindOf = (file: FoundFile) => fileKind(file.name, file.content_type);
  const kinds = FILE_KINDS.filter((kind) => files.some((file) => kindOf(file) === kind));
  // Another search may have no files of the chosen kind: then show everything again.
  const selected = kinds.length > 1 && chosen && kinds.includes(chosen) ? chosen : null;

  return (
    <>
      {kinds.length > 1 && (
        <div role="group" aria-label="Show only" className="flex flex-wrap gap-2">
          {[null, ...kinds].map((kind) => (
            <button
              key={kind}
              type="button"
              aria-pressed={selected === kind}
              data-testid={`search-kind-${kind ?? "all"}`}
              className={cn(
                "h-11 rounded-full border px-4 font-medium outline-none hover:bg-accent focus-visible:ring-[3px] focus-visible:ring-ring",
                "aria-pressed:border-selected aria-pressed:bg-selected",
              )}
              onClick={() => {
                setChosen(kind);
              }}
            >
              {kind ? KIND_LABELS[kind] : "Everything"}
            </button>
          ))}
        </div>
      )}
      <FileTable
        folders={selected ? [] : folders}
        items={selected ? files.filter((file) => kindOf(file) === selected) : files}
        menu={menu}
        onOpen={onOpen}
        foundText={text}
      />
    </>
  );
}
