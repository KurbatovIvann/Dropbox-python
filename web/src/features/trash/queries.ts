import { queryOptions } from "@tanstack/react-query";

import { apiJson, type Schemas } from "@/lib/api";

/** `file_count` and `size` cover all that went to trash inside it. */
export type TrashedItem = Schemas["TrashedOut"];

/** What is in trash, latest first. */
export const trashQuery = queryOptions({
  queryKey: ["trash"],
  queryFn: async () => (await apiJson<Schemas["TrashList"]>("/trash")).items,
});

/** Deletes one item forever, or everything in trash. The server does it in portions. */
export async function deleteForever(id: string | null): Promise<void> {
  const path = id === null ? "/trash" : `/trash/${encodeURIComponent(id)}`;
  let more = true;
  while (more) ({ more } = await apiJson<Schemas["PurgeResult"]>(path, { method: "DELETE" }));
}
