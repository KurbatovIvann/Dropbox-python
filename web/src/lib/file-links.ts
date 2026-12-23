import { queryOptions } from "@tanstack/react-query";

import { apiJson } from "./api";

interface FileLink {
  url: string;
  expires_at: string;
}

const PREVIEW = "preview";

/** A link that shows the file. It works for 5 minutes, so an older one is asked for again. */
export const previewQuery = (id: string) =>
  queryOptions({
    queryKey: [PREVIEW, id],
    queryFn: async () => (await apiJson<FileLink>(`/files/${encodeURIComponent(id)}/preview`)).url,
    staleTime: 4 * 60_000,
    gcTime: 4 * 60_000,
    // What is on screen has loaded already; a new link would only load it again.
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

/** For refreshing the lists after a change: links to the content stay good. */
export const isNotPreview = ({ queryKey }: { queryKey: readonly unknown[] }) =>
  queryKey[0] !== PREVIEW;

/** Saves the file. The answer is an attachment, so the page stays where it is. */
export async function downloadFile(id: string): Promise<void> {
  const { url } = await apiJson<FileLink>(`/files/${encodeURIComponent(id)}/download`);
  window.location.assign(url);
}
