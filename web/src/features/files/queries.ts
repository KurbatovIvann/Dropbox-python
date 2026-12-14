import { queryOptions, type QueryClient } from "@tanstack/react-query";

import { apiJson, type FileItem } from "@/lib/api";

export const filesQueryKey = ["files"] as const;

export const filesQuery = queryOptions({
  queryKey: filesQueryKey,
  queryFn: async () => (await apiJson<{ items: FileItem[] }>("/files")).items,
});

/** Show a just-uploaded file at once, then refetch so the list matches the server. */
export async function addUploadedFile(queryClient: QueryClient, file: FileItem): Promise<void> {
  queryClient.setQueryData<FileItem[]>(filesQueryKey, (items = []) => [
    file,
    ...items.filter((item) => item.id !== file.id),
  ]);
  await queryClient.invalidateQueries({ queryKey: filesQueryKey });
}
