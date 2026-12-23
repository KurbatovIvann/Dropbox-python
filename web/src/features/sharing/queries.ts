import { queryOptions } from "@tanstack/react-query";

import { apiJson, apiSend } from "@/lib/api";

export interface SharedLink {
  id: string;
  token: string;
  /** The file it opens. */
  node_id: string;
  name: string;
  size: number;
  content_type: string | null;
  created_at: string;
  expires_at: string;
  download_count: number;
  max_downloads: number;
  /** People reported the file, so the link does not work for now. */
  paused: boolean;
}

export const LINK_DAYS = [1, 7, 30] as const;
export type LinkDays = (typeof LINK_DAYS)[number];

/** The links of this account that have not expired and are not turned off. */
export const linksQuery = queryOptions({
  queryKey: ["links"],
  queryFn: async () => (await apiJson<{ items: SharedLink[] }>("/links")).items,
});

export const createLink = (fileId: string, days: LinkDays) =>
  apiJson<SharedLink>(`/nodes/${encodeURIComponent(fileId)}/link`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ days }),
  });

export async function turnOffLink(id: string): Promise<void> {
  await apiSend(`/links/${encodeURIComponent(id)}`, { method: "DELETE" });
}

/** Why a link that has not expired does not open. Null while it does. */
export function whyStopped(link: SharedLink): { short: string; long: string } | null {
  if (link.paused) {
    return {
      short: "Paused",
      long: "This link no longer opens, because several people reported the file.",
    };
  }
  if (link.download_count >= link.max_downloads) {
    return {
      short: "Used up",
      long: `This link no longer opens: it was used for ${String(link.max_downloads)} downloads, the most a link allows. Turn it off to make a new one.`,
    };
  }
  return null;
}

/** The address to send to someone. */
export const linkAddress = ({ token }: SharedLink) => `${window.location.origin}/s/${token}`;
