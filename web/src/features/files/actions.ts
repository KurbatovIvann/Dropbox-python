import { useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import { useNotify } from "@/components/Notice";
import { apiJson, type FileItem, type FolderItem } from "@/lib/api";
import { reasonOf } from "@/lib/api-error";
import { focusPageTitle } from "@/lib/focus";
import { restoreItem, trashItem } from "@/lib/trash";
import { downloadFile, isNotPreview } from "@/lib/file-links";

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
      await queryClient.invalidateQueries({ predicate: isNotPreview });
    },
    [id, queryClient],
  );
}

/** Moves a file or a folder to trash at once, and offers to undo it. Failures show in the notice. */
export function useTrashItem({ id, name }: Item) {
  const queryClient = useQueryClient();
  const notify = useNotify();
  return useCallback(async () => {
    const undo = async () => {
      try {
        const restored = await restoreItem(id);
        await queryClient.invalidateQueries({ predicate: isNotPreview });
        notify({ text: `“${restored.name}” is back.` });
      } catch (error) {
        notify({ text: `Could not restore “${name}”. ${reasonOf(error)}`, isError: true });
      }
    };
    try {
      await trashItem(id);
      await queryClient.invalidateQueries({ predicate: isNotPreview });
      notify({ text: `“${name}” is in trash.`, action: { label: "Undo", run: undo } });
      focusPageTitle();
    } catch (error) {
      notify({ text: `Could not move “${name}” to trash. ${reasonOf(error)}`, isError: true });
    }
  }, [id, name, notify, queryClient]);
}

/** Saves a file on this device. A failure shows in the notice. */
export function useDownload({ id, name }: Item) {
  const notify = useNotify();
  return useCallback(async () => {
    try {
      await downloadFile(id);
    } catch (error) {
      notify({ text: `Could not download “${name}”. ${reasonOf(error)}`, isError: true });
    }
  }, [id, name, notify]);
}
