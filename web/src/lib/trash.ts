import { apiJson, apiSend, type Schemas } from "./api";

const node = (id: string) => `/nodes/${encodeURIComponent(id)}`;

export async function trashItem(id: string): Promise<void> {
  await apiSend(`${node(id)}/trash`, { method: "POST" });
}

/** Says where the item is now: at the top level if its folder is gone, renamed if it had to be. */
export const restoreItem = (id: string) =>
  apiJson<Schemas["NodeOut"]>(`${node(id)}/restore`, { method: "POST" });
