import { useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import { apiJson, type FileItem, type FolderItem } from "@/lib/api";

import { foldersQueryKey } from "./queries";

/** A row of a list: a file or a folder. */
export type Item = FileItem | FolderItem;

export const isFolder = (item: Item): item is FolderItem => "file_count" in item;

const json = (method: string, body: object): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export function useCreateFolder() {
  const queryClient = useQueryClient();
  return useCallback(
    async (name: string, parentId: string | null) => {
      const folder = await apiJson<FolderItem>(
        "/folders",
        json("POST", { name, parent_id: parentId }),
      );
      await queryClient.invalidateQueries({ queryKey: foldersQueryKey });
      return folder;
    },
    [queryClient],
  );
}

/** Renames (`name`) or moves (`parent_id`, null for the top level) a file or a folder. */
export function useChangeItem(id: string) {
  const queryClient = useQueryClient();
  return useCallback(
    async (change: { name: string } | { parent_id: string | null }) => {
      await apiJson(`/nodes/${encodeURIComponent(id)}`, json("PATCH", change));
      // It can be in any list: a folder, all files, Recent, the search results.
      await queryClient.invalidateQueries();
    },
    [id, queryClient],
  );
}
