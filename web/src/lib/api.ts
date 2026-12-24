import type { components } from "./api-schema.gen";
import { getAccessToken, signOut } from "./auth";

// The one way the SPA calls /api/v1. Every request carries `Authorization: Bearer <JWT>` (ADR-006).
// A 401 asks Neon Auth for a new JWT and retries once; a second 401 signs the user out. If Neon Auth
// does not answer, the request fails like any other without a network, and the session stays.

const API_PREFIX = "/api/v1";

/** An RFC 9457 problem+json error from the API. */
export class ApiError extends Error {
  readonly status: number;
  readonly title: string;
  readonly detail: string | null;
  /** For the code to act on, where the API gives one. */
  readonly code: string | null;

  constructor(status: number, title: string, detail: string | null, code: string | null = null) {
    super(detail ?? title);
    this.name = "ApiError";
    this.status = status;
    this.title = title;
    this.detail = detail;
    this.code = code;
  }
}

async function toApiError(response: Response): Promise<ApiError> {
  let problem: { title?: unknown; detail?: unknown; code?: unknown } = {};
  try {
    problem = (await response.json()) as typeof problem;
  } catch {
    // Not JSON (e.g. a proxy error page): fall back to the status text.
  }
  const title = typeof problem.title === "string" ? problem.title : response.statusText;
  const detail = typeof problem.detail === "string" ? problem.detail : null;
  const code = typeof problem.code === "string" ? problem.code : null;
  return new ApiError(response.status, title || `HTTP ${response.status}`, detail, code);
}

/** `fetch` for /api/v1 paths with the bearer token. The body must be replayable (string, Blob…). */
export async function apiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const url = new URL(`${API_PREFIX}${path}`, window.location.origin);
  const send = (token: string | null) => {
    const headers = new Headers(init.headers);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    return fetch(url, { ...init, headers });
  };

  const first = await send(await getAccessToken());
  if (first.status !== 401) return first;

  const fresh = await getAccessToken({ forceRefresh: true });
  if (fresh) {
    const second = await send(fresh);
    if (second.status !== 401) return second;
    await signOut();
    return second;
  }
  await signOut();
  return first;
}

/** A request whose answer matters only as a success; throws ApiError for non-2xx answers. */
export async function apiSend(path: string, init: RequestInit = {}): Promise<Response> {
  const response = await apiFetch(path, init);
  if (!response.ok) throw await toApiError(response);
  return response;
}

/** JSON request; throws ApiError for non-2xx answers. */
export async function apiJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  return (await (await apiSend(path, init)).json()) as T;
}

/** A request with a JSON body. Check the body where it is written: `satisfies Schemas["…"]`. */
export const jsonBody = (method: string, body: object): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/** For what anyone may ask: nothing in the request says who is asking, or from which page. */
export async function publicSend(path: string, init: RequestInit = {}): Promise<Response> {
  const url = new URL(`${API_PREFIX}/public${path}`, window.location.origin);
  const response = await fetch(url, {
    ...init,
    credentials: "omit",
    referrerPolicy: "no-referrer",
  });
  if (!response.ok) throw await toApiError(response);
  return response;
}

/** What the API sends and takes, generated from its schema (`pnpm api:update`). */
export type Schemas = components["schemas"];

/** A ready file. */
export type FileItem = Schemas["FileOut"];
/** A folder. The count and the size cover everything below it. */
export type FolderItem = Schemas["FolderOut"];
/** For what comes from anywhere, as in search: the folders it is in, the topmost first. */
export type Located = Pick<Schemas["FoundFileOut"], "path">;
