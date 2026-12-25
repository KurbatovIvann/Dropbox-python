import { queryOptions, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";

import { ApiError, apiJson, type FileItem, type Schemas } from "@/lib/api";

/** Every file, whichever folder it is in, newest first. */
export const filesQueryKey = ["files"] as const;

export const filesQuery = queryOptions({
  queryKey: filesQueryKey,
  queryFn: async () => (await apiJson<Schemas["FileList"]>("/files")).items,
});

/** The breadcrumbs go from the top folder down to the opened one; empty at the top level. */
export type FolderContents = Schemas["FolderContentsOut"];

export const foldersQueryKey = ["folders"] as const;

/** What is in one folder; `null` is the top level. */
export const folderQuery = (id: string | null) =>
  queryOptions({
    queryKey: [...foldersQueryKey, id ?? "root"],
    queryFn: () => apiJson<FolderContents>(`/folders/${encodeURIComponent(id ?? "root")}`),
  });

/**
 * The way to a folder. While it loads, the folder it was opened from has the answer already.
 * Undefined if nobody knows yet, as after a reload.
 */
export function useBreadcrumbs(id: string | null): FolderContents["breadcrumbs"] | undefined {
  const queryClient = useQueryClient();
  // Only reads what the page itself loads.
  const { data } = useQuery({ ...folderQuery(id), enabled: false });
  if (data) return data.breadcrumbs;
  if (id === null) return [];
  for (const [, parent] of queryClient.getQueriesData<FolderContents>({
    queryKey: foldersQueryKey,
  })) {
    const folder = parent?.folders.find((child) => child.id === id);
    if (parent && folder) return [...parent.breadcrumbs, { id, name: folder.name }];
  }
  return undefined;
}

/** Whether the API said that there is no such folder. False while it loads. */
export function useIsMissingFolder(id: string | null): boolean {
  // Only reads what the page itself loads.
  const { error } = useQuery({ ...folderQuery(id), enabled: false });
  // 422: the address holds something that is not even an id.
  return id !== null && error instanceof ApiError && [404, 422].includes(error.status);
}

/** Show a just-uploaded file at once in the lists that are loaded, then load them again. */
export async function addUploadedFile(queryClient: QueryClient, file: FileItem): Promise<void> {
  const add = (items: FileItem[]) => [file, ...items.filter((item) => item.id !== file.id)];
  queryClient.setQueryData(filesQuery.queryKey, (items) => items && add(items));
  queryClient.setQueryData(
    folderQuery(file.parent_id).queryKey,
    (contents) => contents && { ...contents, files: add(contents.files) },
  );
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: filesQueryKey }),
    // Every folder: the counts above this one change too.
    queryClient.invalidateQueries({ queryKey: foldersQueryKey }),
  ]);
}
