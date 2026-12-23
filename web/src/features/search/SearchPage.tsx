import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { FileTable, type OpenFile, type RenderMenu } from "@/components/FileList";
import { Page } from "@/components/Page";
import { Centered, LoadFailed, RowsSkeleton } from "@/components/page-states";
import { Button } from "@/components/ui/button";
import { FILE_KINDS, fileKind, KIND_LABELS, type FileKind } from "@/lib/file-kind";
import { cn } from "@/lib/utils";

import { MAX_RESULTS, MIN_LENGTH, searchQuery, type FoundFile } from "./queries";

interface SearchPageProps {
  text: string;
  /** What can be done with a file comes from outside: features do not know each other. */
  menu: RenderMenu;
  onOpen: OpenFile;
  onClear: () => void;
}

/** `/search?q=`: the files whose names contain `text`. */
export function SearchPage({ text, menu, onOpen, onClear }: SearchPageProps) {
  const search = useQuery(searchQuery(text));

  if (text.length < MIN_LENGTH) {
    return (
      <Page title="Search">
        <p className="text-muted-foreground">Type at least {MIN_LENGTH} characters of a name.</p>
      </Page>
    );
  }

  const found = search.data ?? [];
  // Old results may stay while new ones load, but an old "nothing" says nothing about the new text.
  const loading = search.isPending || (search.isPlaceholderData && found.length === 0);
  return (
    <Page
      title="Results"
      note={
        <p
          role="status"
          className="min-w-0 truncate text-muted-foreground"
          data-testid="search-note"
        >
          {search.isSuccess && !search.isPlaceholderData && countMatches(found.length, text)}
        </p>
      }
    >
      {loading && (
        <div role="status" aria-label="Searching" data-testid="search-skeleton">
          <RowsSkeleton />
        </div>
      )}
      {search.isError && (
        <LoadFailed
          title="Could not search your files."
          name="search"
          error={search.error}
          retrying={search.isFetching}
          onRetry={() => void search.refetch()}
        />
      )}
      {search.isSuccess && !loading && found.length === 0 && (
        <Centered>
          <h2 className="max-w-full font-display text-2xl font-semibold tracking-tight wrap-anywhere">
            Nothing is called “{text}”
          </h2>
          <p className="max-w-sm text-muted-foreground">
            Search looks at file names only. Try a shorter part of the name.
          </p>
          <Button variant="outline" className="mt-2" data-testid="search-clear" onClick={onClear}>
            Clear search
          </Button>
        </Centered>
      )}
      {found.length > 0 && <Results found={found} text={text} menu={menu} onOpen={onOpen} />}
    </Page>
  );
}

function countMatches(count: number, text: string): string {
  if (count >= MAX_RESULTS) return `The ${String(MAX_RESULTS)} newest matches for ${text}`;
  return `${String(count)} ${count === 1 ? "match" : "matches"} for ${text}`;
}

interface ResultsProps {
  found: FoundFile[];
  text: string;
  menu: RenderMenu;
  onOpen: OpenFile;
}

function Results({ found, text, menu, onOpen }: ResultsProps) {
  const [chosen, setChosen] = useState<FileKind | null>(null);
  const kindOf = (file: FoundFile) => fileKind(file.name, file.content_type);
  const kinds = FILE_KINDS.filter((kind) => found.some((file) => kindOf(file) === kind));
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
        items={selected ? found.filter((file) => kindOf(file) === selected) : found}
        menu={menu}
        onOpen={onOpen}
        foundText={text}
      />
    </>
  );
}
