import { keepPreviousData, queryOptions } from "@tanstack/react-query";

import { apiJson, type FileItem } from "@/lib/api";

/** The server refuses shorter and longer queries. */
export const MIN_LENGTH = 2;
export const MAX_LENGTH = 255;
/** The server sends no more matches than this. */
export const MAX_RESULTS = 50;

export type FoundFile = FileItem & { folder: { id: string; name: string } | null };

export const searchQueryKey = ["search"] as const;

export const searchQuery = (text: string) =>
  queryOptions({
    queryKey: [...searchQueryKey, text],
    queryFn: async ({ signal }) => {
      const query = new URLSearchParams({ q: text });
      return (await apiJson<{ items: FoundFile[] }>(`/search?${query.toString()}`, { signal }))
        .items;
    },
    enabled: text.length >= MIN_LENGTH,
    // The last results stay while the next ones load, so the page does not flicker as you type.
    placeholderData: keepPreviousData,
  });

/** The text in the address. The router reads a typed-in ?q=2026 as a number. */
export function searchText({ q }: { q?: unknown }): string {
  return typeof q === "string" || typeof q === "number" ? String(q).trim() : "";
}
