import { queryOptions } from "@tanstack/react-query";

import { apiJson } from "@/lib/api";

export interface TrashedItem {
  id: string;
  kind: "file" | "folder";
  name: string;
  content_type: string | null;
  /** With everything that went to trash inside it. */
  file_count: number;
  size: number;
  /** The folder it was in; null at the top level. */
  folder_name: string | null;
  trashed_at: string;
  delete_at: string;
  /** Deleting it forever began and did not finish: it cannot come back. */
  deleting: boolean;
}

/** What is in trash, latest first. */
export const trashQuery = queryOptions({
  queryKey: ["trash"],
  queryFn: async () => (await apiJson<{ items: TrashedItem[] }>("/trash")).items,
});

/** Deletes one item forever, or everything in trash. The server does it in portions. */
export async function deleteForever(id: string | null): Promise<void> {
  const path = id === null ? "/trash" : `/trash/${encodeURIComponent(id)}`;
  let more = true;
  while (more) ({ more } = await apiJson<{ more: boolean }>(path, { method: "DELETE" }));
}
