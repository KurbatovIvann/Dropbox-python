import { getAccessToken, signOut } from "./auth";

// The one way the SPA calls /api/v1. Every request carries `Authorization: Bearer <JWT>` (ADR-006).
// A 401 asks Neon Auth for a new JWT and retries once; a second 401 signs the user out.

const API_PREFIX = "/api/v1";

/** An RFC 9457 problem+json error from the API. */
export class ApiError extends Error {
  readonly status: number;
  readonly title: string;
  readonly detail: string | null;

  constructor(status: number, title: string, detail: string | null) {
    super(detail ?? title);
    this.name = "ApiError";
    this.status = status;
    this.title = title;
    this.detail = detail;
  }
}

async function toApiError(response: Response): Promise<ApiError> {
  let problem: { title?: unknown; detail?: unknown } = {};
  try {
    problem = (await response.json()) as typeof problem;
  } catch {
    // Not JSON (e.g. a proxy error page): fall back to the status text.
  }
  const title = typeof problem.title === "string" ? problem.title : response.statusText;
  const detail = typeof problem.detail === "string" ? problem.detail : null;
  return new ApiError(response.status, title || `HTTP ${String(response.status)}`, detail);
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

/** JSON request; throws ApiError for non-2xx answers. */
export async function apiJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await apiFetch(path, init);
  if (!response.ok) throw await toApiError(response);
  return (await response.json()) as T;
}
