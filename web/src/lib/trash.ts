import { apiJson, apiSend } from "./api";

const node = (id: string) => `/nodes/${encodeURIComponent(id)}`;

export async function trashItem(id: string): Promise<void> {
  await apiSend(`${node(id)}/trash`, { method: "POST" });
}

/** Where a restored item is now: at the top level if its folder is gone, renamed if it had to be. */
export interface RestoredItem {
  id: string;
  name: string;
  parent_id: string | null;
}

export const restoreItem = (id: string) =>
  apiJson<RestoredItem>(`${node(id)}/restore`, { method: "POST" });
