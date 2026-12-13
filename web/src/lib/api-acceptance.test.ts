import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from "vitest";

import { apiFetch, apiJson } from "./api";
import { getAuthState, setAuthAdapter, type AuthAdapter } from "./auth";

// QA acceptance tests for DRO-27 (ADR-010): "Every API request carries Authorization: Bearer <JWT>;
// a 401 refreshes the token once, then signs out." Written from the criterion, not the code.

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

const user = { id: "u1", email: "cy@example.com" };

/** JWTs jwt-1, jwt-2, ...: each forced refresh hands out the next one. */
function rotatingAdapter() {
  let generation = 1;
  const adapter = {
    getSession: vi.fn(({ forceRefresh = false } = {}) => {
      if (forceRefresh) generation += 1;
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

const unauthorized = () =>
  HttpResponse.json(
    { type: "about:blank", title: "Unauthorized", status: 401, detail: "Expired." },
    { status: 401, headers: { "Content-Type": "application/problem+json" } },
  );

interface Seen {
  method: string;
  path: string;
  auth: string | null;
  body: string;
}

/** Answers every /api/v1 call; `reject` decides which bearer tokens get a 401. */
function recordAll(reject: (auth: string | null) => boolean) {
  const seen: Seen[] = [];
  server.use(
    http.all("*/api/v1/*", async ({ request }) => {
      const auth = request.headers.get("Authorization");
      seen.push({
        method: request.method,
        path: new URL(request.url).pathname,
        auth,
        body: await request.text(),
      });
      return reject(auth) ? unauthorized() : HttpResponse.json({ ok: true });
    }),
  );
  return seen;
}

describe("bearer on every API request", () => {
  it("is sent on GET and POST to any /api/v1 path, keeping the caller's headers", async () => {
    rotatingAdapter();
    const seen = recordAll(() => false);

    await apiJson("/me");
    await apiJson("/files");
    await apiJson("/uploads", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "a.txt", size: 3, content_type: "text/plain" }),
    });
    await apiFetch("/uploads/abc/complete", { method: "POST" });

    expect(seen.map((s) => `${s.method} ${s.path}`)).toEqual([
      "GET /api/v1/me",
      "GET /api/v1/files",
      "POST /api/v1/uploads",
      "POST /api/v1/uploads/abc/complete",
    ]);
    expect(seen.every((s) => s.auth === "Bearer jwt-1")).toBe(true);
  });

  it("overrides a stale Authorization header passed by the caller", async () => {
    rotatingAdapter();
    const seen = recordAll(() => false);

    await apiFetch("/me", { headers: { Authorization: "Bearer stale" } });

    expect(seen.map((s) => s.auth)).toEqual(["Bearer jwt-1"]);
  });
});

describe("401 refreshes once, then signs out", () => {
  it("retries a POST once with the new token and the same body", async () => {
    const adapter = rotatingAdapter();
    const seen = recordAll((auth) => auth === "Bearer jwt-1");
    const body = JSON.stringify({ name: "a.txt", size: 3, content_type: "text/plain" });

    const response = await apiFetch("/uploads", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body,
    });

    expect(response.status).toBe(200);
    expect(seen.map((s) => [s.auth, s.body])).toEqual([
      ["Bearer jwt-1", body],
      ["Bearer jwt-2", body],
    ]);
    expect(adapter.signOut).not.toHaveBeenCalled();
    expect(getAuthState()).toMatchObject({ status: "signed-in" });
  });

  it("never refreshes more than once for one request", async () => {
    const adapter = rotatingAdapter();
    const seen = recordAll(() => true);

    await expect(apiJson("/files")).rejects.toMatchObject({ status: 401 });

    expect(seen).toHaveLength(2);
    const refreshes = adapter.getSession.mock.calls.filter(
      ([options]) => (options as { forceRefresh?: boolean } | undefined)?.forceRefresh,
    );
    expect(refreshes).toHaveLength(1);
    expect(adapter.signOut).toHaveBeenCalledOnce();
    expect(getAuthState()).toEqual({ status: "signed-out" });
  });

  it("lets parallel requests recover from a 401 without signing out", async () => {
    const adapter = rotatingAdapter();
    const seen = recordAll((auth) => auth === "Bearer jwt-1");

    const responses = await Promise.all([apiFetch("/me"), apiFetch("/files"), apiFetch("/me")]);

    expect(responses.map((r) => r.status)).toEqual([200, 200, 200]);
    expect(seen.filter((s) => s.auth === "Bearer jwt-1")).toHaveLength(3);
    expect(seen.length).toBeLessThanOrEqual(6);
    expect(adapter.signOut).not.toHaveBeenCalled();
  });

  it("does not sign out on non-401 errors", async () => {
    const adapter = rotatingAdapter();
    server.use(
      http.get("*/api/v1/files", () =>
        HttpResponse.json(
          { title: "Server error", status: 500, detail: "Boom" },
          { status: 500, headers: { "Content-Type": "application/problem+json" } },
        ),
      ),
    );

    await expect(apiJson("/files")).rejects.toMatchObject({ status: 500, detail: "Boom" });
    expect(adapter.signOut).not.toHaveBeenCalled();
  });
});
