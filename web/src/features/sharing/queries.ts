import { queryOptions } from "@tanstack/react-query";

import { apiJson, apiSend, jsonBody, publicSend, type Schemas } from "@/lib/api";

/** `paused`: people reported the file, so the link does not work for now. */
export type SharedLink = Schemas["LinkOut"];

export type LinkDays = Schemas["LinkRequest"]["days"];
export const LINK_DAYS = [1, 7, 30] as const satisfies LinkDays[];

/** The links of this account that have not expired and are not turned off. */
export const linksQuery = queryOptions({
  queryKey: ["links"],
  queryFn: async () => (await apiJson<Schemas["LinkList"]>("/links")).items,
});

export const createLink = (fileId: string, days: LinkDays) =>
  apiJson<SharedLink>(
    `/nodes/${encodeURIComponent(fileId)}/link`,
    jsonBody("POST", { days } satisfies Schemas["LinkRequest"]),
  );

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

/** What a visitor learns about a shared file. Never whose it is. */
export type PublicFile = Schemas["SharedFileOut"];

const publicPath = (token: string) => `/links/${encodeURIComponent(token)}`;

export const publicFileQuery = (token: string) =>
  queryOptions({
    queryKey: ["public-link", token],
    queryFn: async () => (await (await publicSend(publicPath(token))).json()) as PublicFile,
  });

/** The picture itself. It is not counted as a download. */
export const publicPreviewQuery = (token: string) =>
  queryOptions({
    queryKey: ["public-link", token, "preview"],
    queryFn: async () => {
      const response = await publicSend(`${publicPath(token)}/preview`);
      return ((await response.json()) as Schemas["FileLinkOut"]).url;
    },
    // The address works for 5 minutes, but what is on screen has loaded already.
    staleTime: Infinity,
    gcTime: 0,
  });

/** Saves the file. The answer is an attachment, so the page stays where it is. */
export async function downloadPublicFile(token: string): Promise<void> {
  const response = await publicSend(`${publicPath(token)}/download`, { method: "POST" });
  window.location.assign(((await response.json()) as Schemas["FileLinkOut"]).url);
}

export type ReportReason = Schemas["ReportIn"]["reason"];
export const REPORT_REASONS: Record<ReportReason, string> = {
  malware: "It has a virus or other malware",
  phishing: "It tries to trick people, for example out of a password",
  illegal: "It is against the law",
  other: "Something else",
};

export async function reportFile(token: string, reason: ReportReason): Promise<void> {
  await publicSend(
    `${publicPath(token)}/report`,
    jsonBody("POST", { reason } satisfies Schemas["ReportIn"]),
  );
}
