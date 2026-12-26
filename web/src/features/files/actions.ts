import { useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import { useNotify, type ReplaceNotice } from "@/components/Notice";
import { apiJson, jsonBody, type FileItem, type FolderItem, type Schemas } from "@/lib/api";
import { reasonOf } from "@/lib/api-error";
import { focusPageTitle } from "@/lib/focus";
import { LEAVING, type Leaving } from "@/lib/leaving";
import { restoreItem, trashItem } from "@/lib/trash";
import { downloadFile, refreshLists } from "@/lib/file-links";

import { filesQuery, folderQuery, foldersQueryKey, type FolderContents } from "./queries";

/** A row of a list: a file or a folder. */
export type Item = FileItem | FolderItem;

export const isFolder = (item: Item): item is FolderItem => "file_count" in item;

export function useCreateFolder() {
  const queryClient = useQueryClient();
  return useCallback(
    async (name: string, parentId: string | null) => {
      const folder = await apiJson<FolderItem>(
        "/folders",
        jsonBody("POST", { name, parent_id: parentId } satisfies Schemas["FolderRequest"]),
      );
      // On the page at once. The answer from the server puts it in its place in the order.
      queryClient.setQueryData(
        folderQuery(parentId).queryKey,
        (contents) => contents && { ...contents, folders: [...contents.folders, folder] },
      );
      void refreshLists(queryClient);
      return folder;
    },
    [queryClient],
  );
}

type Change = { name: string } | { parent_id: string | null };

/** What the server has just done, shown before the lists are loaded again. "trashed" takes it out. */
function showChange(queryClient: QueryClient, id: string, change: Change | "trashed") {
  const without = <T extends { id: string }>(items: T[]) => items.filter((item) => item.id !== id);
  const update = <T extends { id: string }>(items: T[]) =>
    change === "trashed"
      ? without(items)
      : items.map((item) => (item.id === id ? { ...item, ...change } : item));
  queryClient.setQueryData(filesQuery.queryKey, (files) => files && update(files));
  // A moved item leaves the folder it was in. The new one gets it from the server.
  const inFolder = change !== "trashed" && "parent_id" in change ? without : update;
  for (const [queryKey, contents] of queryClient.getQueriesData<FolderContents>({
    queryKey: foldersQueryKey,
  })) {
    if (!contents) continue;
    queryClient.setQueryData<FolderContents>(queryKey, {
      ...contents,
      folders: inFolder(contents.folders),
      files: inFolder(contents.files),
    });
  }
}

/** Renames (`name`) or moves (`parent_id`, null for the top level) a file or a folder. */
export function useChangeItem(id: string) {
  const queryClient = useQueryClient();
  return useCallback(
    async (change: Change) => {
      await apiJson(
        `/nodes/${encodeURIComponent(id)}`,
        jsonBody("PATCH", change satisfies Schemas["NodeChange"]),
      );
      showChange(queryClient, id, change);
      void refreshLists(queryClient);
    },
    [id, queryClient],
  );
}

/** Moves a file or a folder to trash at once, and offers to undo it. Failures show in the notice. */
export function useTrashItem({ id, name }: Item) {
  const queryClient = useQueryClient();
  const notify = useNotify();
  const undo = async (replaceNotice: ReplaceNotice) => {
    try {
      const restored = await restoreItem(id);
      await refreshLists(queryClient);
      replaceNotice({ text: `“${restored.name}” is back.` });
    } catch (error) {
      replaceNotice({ text: `Could not restore “${name}”. ${reasonOf(error)}`, isError: true });
    }
  };
  const { mutate } = useMutation({
    mutationKey: LEAVING,
    mutationFn: (item: Leaving) => trashItem(item.id),
    onMutate: () => {
      const replaceNotice = notify({ text: `Moving “${name}” to trash…`, isBusy: true });
      focusPageTitle();
      return replaceNotice;
    },
    onSuccess: async (_answer, _item, replaceNotice) => {
      showChange(queryClient, id, "trashed");
      replaceNotice({
        text: `“${name}” is in trash.`,
        action: { label: "Undo", run: () => undo(replaceNotice) },
      });
      await refreshLists(queryClient);
    },
    onError: (error, _item, replaceNotice = notify) => {
      replaceNotice({
        text: `Could not move “${name}” to trash. ${reasonOf(error)}`,
        isError: true,
      });
    },
  });
  return () => {
    mutate({ id });
  };
}

/** Saves a file on this device. The notice says how it goes, since nothing else on the page does. */
export function useDownload({ id, name }: Item) {
  const notify = useNotify();
  const { mutate, isPending } = useMutation({
    mutationFn: () => downloadFile(id),
    onMutate: () => notify({ text: `Preparing “${name}”…`, isBusy: true }),
    onSuccess: (_answer, _variables, replaceNotice) => {
      replaceNotice({ text: `“${name}” is downloading.` });
    },
    onError: (error, _variables, replaceNotice = notify) => {
      replaceNotice({ text: `Could not download “${name}”. ${reasonOf(error)}`, isError: true });
    },
  });
  return () => {
    if (!isPending) mutate();
  };
}
