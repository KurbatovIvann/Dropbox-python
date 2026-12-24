import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll } from "vitest";

import type { FileItem, FolderItem, Schemas } from "@/lib/api";

/** A fake server for one test file. A request that it does not know fails. */
export function fakeServer(...handlers: Parameters<typeof setupServer>) {
  const server = setupServer(...handlers);
  beforeAll(() => {
    server.listen({ onUnhandledFrame: "error" });
  });
  afterEach(() => {
    server.resetHandlers();
  });
  afterAll(() => {
    server.close();
  });
  return server;
}

/** An answer of the API. TypeScript checks it against the schema, so a fake cannot drift from the API. */
export const apiAnswer = <Name extends keyof Schemas>(
  _name: Name,
  body: Schemas[Name],
  status = 200,
) => HttpResponse.json(body, { status });

/** An error of the API (RFC 9457). `code` tells apart errors with the same status. */
export const problem = (status: number, detail: string, code?: string) =>
  HttpResponse.json(
    { type: "about:blank", title: "Problem", status, detail, ...(code && { code }) },
    { status, headers: { "Content-Type": "application/problem+json" } },
  );

export const ANN = "ann@example.com";
export const ME: Schemas["Me"] = {
  id: "u1",
  email: ANN,
  email_verified: true,
  quota_bytes: 250 * 1024 * 1024,
  used_bytes: 0,
  reserved_bytes: 0,
};
/** Who is signed in. Give `used_bytes` where a test looks at the space. */
export const getMe = (more: Partial<Schemas["Me"]> = {}) =>
  http.get("*/api/v1/me", () => apiAnswer("Me", { ...ME, ...more }));

/** The lists behind the Files page, when everything is at the top level. */
export const getFiles = (files: () => FileItem[], folders: () => FolderItem[] = () => []) => [
  http.get("*/api/v1/files", () => apiAnswer("FileList", { items: files() })),
  http.get("*/api/v1/folders/root", () =>
    apiAnswer("FolderContentsOut", { breadcrumbs: [], folders: folders(), files: files() }),
  ),
];

/** A file at the top level, with its name as its id unless `more` says otherwise. */
export const fakeFile = (name: string, more: Partial<FileItem> = {}): FileItem => ({
  id: name,
  name,
  size: 1024,
  content_type: null,
  created_at: "2026-12-10T08:30:00Z",
  parent_id: null,
  ...more,
});

/** An empty folder at the top level, unless `more` says otherwise. */
export const fakeFolder = (
  id: string,
  name: string,
  more: Partial<FolderItem> = {},
): FolderItem => ({
  id,
  name,
  parent_id: null,
  created_at: "2026-12-10T08:30:00Z",
  file_count: 0,
  size: 0,
  ...more,
});
