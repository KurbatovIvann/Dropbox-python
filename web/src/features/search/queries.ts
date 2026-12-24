import { infiniteQueryOptions, keepPreviousData } from "@tanstack/react-query";

import { apiJson, type Schemas } from "@/lib/api";

/** The server refuses shorter and longer queries. */
export const MIN_LENGTH = 2;
export const MAX_LENGTH = 255;

export type FoundFile = Schemas["FoundFileOut"];
export type FoundFolder = Schemas["FoundFolderOut"];
/** One page, with the `total` on all pages. Folders come before files, better matches first. */
type SearchResults = Schemas["SearchResults"];

export const searchQueryKey = ["search"] as const;

const countItems = (pages: SearchResults[]) =>
  pages.reduce((count, page) => count + page.folders.length + page.items.length, 0);

export const searchQuery = (text: string) =>
  infiniteQueryOptions({
    queryKey: [...searchQueryKey, text],
    queryFn: ({ pageParam, signal }) => {
      const query = new URLSearchParams({ q: text });
      if (pageParam > 0) query.set("offset", String(pageParam));
      return apiJson<SearchResults>(`/search?${query.toString()}`, { signal });
    },
    initialPageParam: 0,
    getNextPageParam: (last, pages) => {
      const loaded = countItems(pages);
      return loaded < last.total ? loaded : undefined;
    },
    select: ({ pages }) => ({
      folders: pages.flatMap((page) => page.folders),
      files: pages.flatMap((page) => page.items),
      total: pages[0]?.total ?? 0,
    }),
    enabled: text.length >= MIN_LENGTH,
    // The last results stay while the next ones load, so the page does not flicker as you type.
    placeholderData: keepPreviousData,
  });

/** The text in the address. The router reads a typed-in ?q=2026 as a number. */
export function searchText({ q }: { q?: unknown }): string {
  return typeof q === "string" || typeof q === "number" ? String(q).trim() : "";
}
