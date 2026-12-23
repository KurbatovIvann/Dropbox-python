import { queryOptions, type QueryClient } from "@tanstack/react-query";

import { apiJson, type FileItem, type FolderItem } from "@/lib/api";

/** Every file, whichever folder it is in, newest first. */
export const filesQueryKey = ["files"] as const;

export const filesQuery = queryOptions({
  queryKey: filesQueryKey,
  queryFn: async () => (await apiJson<{ items: FileItem[] }>("/files")).items,
});

export interface FolderContents {
  /** From the top folder down to the opened one; empty at the top level. */
  breadcrumbs: { id: string; name: string }[];
  folders: FolderItem[];
  files: FileItem[];
}

export const foldersQueryKey = ["folders"] as const;

/** What is in one folder; `null` is the top level. */
export const folderQuery = (id: string | null) =>
  queryOptions({
    queryKey: [...foldersQueryKey, id ?? "root"],
    queryFn: () => apiJson<FolderContents>(`/folders/${encodeURIComponent(id ?? "root")}`),
  });

/** Show a just-uploaded file at once, then refetch so the lists match the server. */
export async function addUploadedFile(queryClient: QueryClient, file: FileItem): Promise<void> {
  const add = (items: FileItem[]) => [file, ...items.filter((item) => item.id !== file.id)];
  queryClient.setQueryData(filesQuery.queryKey, (items) => add(items ?? []));
  queryClient.setQueryData(
    folderQuery(file.parent_id ?? null).queryKey,
    (contents) => contents && { ...contents, files: add(contents.files) },
  );
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: filesQueryKey }),
    // Every folder: the counts above this one change too.
    queryClient.invalidateQueries({ queryKey: foldersQueryKey }),
  ]);
}
