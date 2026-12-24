import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError, apiFetch, apiJson, putToStorage, StorageUploadError } from "./api";
import { getAuthState, refreshSession, setAuthAdapter, type AuthAdapter } from "./auth";

const server = setupServer();
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterEach(() => {
  server.resetHandlers();
});
afterAll(() => {
  server.close();
});
const user = { id: "u1", email: "ann@example.com" };

/** An adapter whose JWT changes on every forced refresh: jwt-1, jwt-2, ... */
function fakeAdapter(options: { refreshFails?: boolean } = {}) {
  let generation = 1;
  const adapter = {
    getSession: vi.fn<AuthAdapter["getSession"]>(({ forceRefresh = false } = {}) => {
      if (forceRefresh) {
        if (options.refreshFails) return Promise.resolve(null);
        generation += 1;
      }
      return Promise.resolve({ user, token: `jwt-${String(generation)}` });
    }),
    signIn: vi.fn(() => Promise.resolve()),
    signUp: vi.fn(() => Promise.resolve({ verificationRequired: true })),
    verifyEmail: vi.fn(() => Promise.resolve()),
    sendVerificationCode: vi.fn(() => Promise.resolve()),
    signOut: vi.fn(() => Promise.resolve()),
  } satisfies AuthAdapter;
  setAuthAdapter(adapter);
  return adapter;
}

function recordAuthHeaders(answer: (auth: string | null) => Response) {
  const seen: (string | null)[] = [];
  server.use(
    http.get("*/api/v1/me", ({ request }) => {
      const auth = request.headers.get("Authorization");
      seen.push(auth);
      return answer(auth);
    }),
  );
  return seen;
}

const unauthorized = () =>
  HttpResponse.json(
    {
      type: "about:blank",
      title: "Unauthorized",
      status: 401,
      detail: "Session expired or invalid.",
    },
    { status: 401, headers: { "Content-Type": "application/problem+json" } },
  );

describe("apiFetch", () => {
  it("sends the JWT as a bearer token to /api/v1", async () => {
    fakeAdapter();
    const seen = recordAuthHeaders(() => HttpResponse.json(user));

    await expect(apiJson("/me")).resolves.toEqual(user);
    expect(seen).toEqual(["Bearer jwt-1"]);
  });

  it("refreshes the token once after a 401 and retries", async () => {
    const adapter = fakeAdapter();
    const seen = recordAuthHeaders((auth) =>
      auth === "Bearer jwt-1" ? unauthorized() : HttpResponse.json(user),
    );

    await expect(apiJson("/me")).resolves.toEqual(user);
    expect(seen).toEqual(["Bearer jwt-1", "Bearer jwt-2"]);
    expect(adapter.signOut).not.toHaveBeenCalled();
  });

  it("signs out when the refreshed token is rejected too", async () => {
    const adapter = fakeAdapter();
    const seen = recordAuthHeaders(() => unauthorized());

    const response = await apiFetch("/me");

    expect(response.status).toBe(401);
    expect(seen).toEqual(["Bearer jwt-1", "Bearer jwt-2"]);
    expect(adapter.signOut).toHaveBeenCalledOnce();
    expect(getAuthState()).toEqual({ status: "signed-out" });
  });

  it("signs out without a retry when no new token can be had", async () => {
    const adapter = fakeAdapter({ refreshFails: true });
    const seen = recordAuthHeaders(() => unauthorized());

    await expect(apiJson("/me")).rejects.toMatchObject({ status: 401 });
    expect(seen).toEqual(["Bearer jwt-1"]);
    expect(adapter.signOut).toHaveBeenCalledOnce();
  });

  it("keeps the session when Neon Auth does not answer", async () => {
    const adapter = fakeAdapter();
    recordAuthHeaders((auth) =>
      auth === "Bearer jwt-1" ? unauthorized() : HttpResponse.json(user),
    );
    await refreshSession();

    adapter.getSession.mockImplementationOnce(() => Promise.resolve({ user, token: "jwt-1" }));
    adapter.getSession.mockImplementationOnce(() =>
      Promise.reject(new TypeError("Failed to fetch")),
    );
    await expect(apiJson("/me")).rejects.toThrow("Failed to fetch");
    expect(adapter.signOut).not.toHaveBeenCalled();
    expect(getAuthState()).toEqual({ status: "signed-in", user });

    await expect(apiJson("/me")).resolves.toEqual(user);
  });

  it("turns problem+json into an ApiError without signing out on 403", async () => {
    const adapter = fakeAdapter();
    recordAuthHeaders(() =>
      HttpResponse.json(
        { title: "Forbidden", status: 403, detail: "This is not yours." },
        { status: 403, headers: { "Content-Type": "application/problem+json" } },
      ),
    );

    const error = await apiJson("/me").catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 403, detail: "This is not yours." });
    expect(adapter.signOut).not.toHaveBeenCalled();
  });

  it("copes with an error body that is not JSON", async () => {
    fakeAdapter();
    recordAuthHeaders(() => new HttpResponse("Bad gateway", { status: 502 }));

    await expect(apiJson("/me")).rejects.toMatchObject({ status: 502, detail: null });
  });
});

describe("putToStorage", () => {
  const URL_ = "https://storage.example.com/bucket/users/u1/f1?X-Amz-Signature=abc";
  // Like the bucket CORS rule (DRO-30): any origin may PUT with a Content-Type header.
  const CORS = { "Access-Control-Allow-Origin": "*" };
  beforeEach(() => {
    server.use(
      http.options(
        "https://storage.example.com/bucket/*",
        () =>
          new HttpResponse(null, {
            status: 204,
            headers: {
              ...CORS,
              "Access-Control-Allow-Methods": "PUT",
              "Access-Control-Allow-Headers": "content-type",
            },
          }),
      ),
    );
  });

  it("PUTs the bytes with the signed headers, without a bearer token or a manual Content-Length", async () => {
    fakeAdapter();
    const seen: { auth: string | null; type: string | null; body: string }[] = [];
    server.use(
      http.put("https://storage.example.com/bucket/*", async ({ request }) => {
        seen.push({
          auth: request.headers.get("Authorization"),
          type: request.headers.get("Content-Type"),
          body: await request.text(),
        });
        return new HttpResponse(null, { status: 200, headers: CORS });
      }),
    );
    const progress: number[] = [];

    await putToStorage(URL_, new Blob(["hello"]), {
      headers: { "Content-Type": "text/plain", "Content-Length": "999" },
      onProgress: (fraction) => progress.push(fraction),
    });

    expect(seen).toEqual([{ auth: null, type: "text/plain", body: "hello" }]);
    expect(progress.at(-1)).toBe(1);
  });

  it("rejects with the storage status when storage refuses the PUT", async () => {
    server.use(
      http.put(
        "https://storage.example.com/bucket/*",
        () => new HttpResponse(null, { status: 403, headers: CORS }),
      ),
    );

    const error = await putToStorage(URL_, new Blob(["x"]), { headers: {} }).catch(
      (e: unknown) => e,
    );

    expect(error).toBeInstanceOf(StorageUploadError);
    expect(error).toMatchObject({ status: 403 });
  });

  it("rejects with status 0 on a network failure", async () => {
    server.use(http.put("https://storage.example.com/bucket/*", () => HttpResponse.error()));

    await expect(putToStorage(URL_, new Blob(["x"]), { headers: {} })).rejects.toMatchObject({
      status: 0,
    });
  });
});
