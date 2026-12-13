import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, describe, expect, it } from "vitest";

import { AuthClientError } from "./auth";
import { createNeonAuthAdapter, jwtExpiresAt, toAuthError } from "./neon-auth";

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
const AUTH = "https://auth.example.test/neondb/auth";
const user = { id: "u1", email: "ann@example.com", emailVerified: true, name: "ann" };

function jwt(expSeconds: number, n = 1): string {
  const part = (o: object) => btoa(JSON.stringify(o)).replace(/=+$/, "");
  return `${part({ alg: "EdDSA" })}.${part({ sub: "u1", exp: expSeconds, n })}.sig`;
}

const inMinutes = (m: number) => Math.floor(Date.now() / 1000) + m * 60;

/** /get-session answers with a new JWT each time, like Neon Auth's jwt plugin. */
function serveSession(expSeconds: number) {
  let calls = 0;
  server.use(
    http.get(`${AUTH}/get-session`, () => {
      calls += 1;
      return HttpResponse.json(
        { session: { id: "s1", token: "opaque", userId: "u1" }, user },
        { headers: { "set-auth-jwt": jwt(expSeconds, calls) } },
      );
    }),
  );
  return () => calls;
}

describe("createNeonAuthAdapter", () => {
  it("reads the JWT from the set-auth-jwt header and caches it", async () => {
    const exp = inMinutes(15);
    const calls = serveSession(exp);
    const auth = createNeonAuthAdapter(AUTH);

    const first = await auth.getSession();
    const second = await auth.getSession();

    expect(first).toEqual({
      user: { id: "u1", email: "ann@example.com" },
      token: jwt(exp, 1),
    });
    expect(second).toBe(first);
    expect(calls()).toBe(1);
  });

  it("fetches a new JWT on forceRefresh and when the cached one is about to expire", async () => {
    const calls = serveSession(inMinutes(0.25));
    const auth = createNeonAuthAdapter(AUTH);

    await auth.getSession();
    await auth.getSession();
    await auth.getSession({ forceRefresh: true });

    expect(calls()).toBe(3);
  });

  it("returns null when there is no session", async () => {
    server.use(http.get(`${AUTH}/get-session`, () => HttpResponse.json(null)));

    await expect(createNeonAuthAdapter(AUTH).getSession()).resolves.toBeNull();
  });

  it("maps wrong credentials to invalid_credentials", async () => {
    server.use(
      http.post(`${AUTH}/sign-in/email`, () =>
        HttpResponse.json(
          { code: "INVALID_EMAIL_OR_PASSWORD", message: "Invalid email or password" },
          { status: 401 },
        ),
      ),
    );

    await expect(
      createNeonAuthAdapter(AUTH).signIn("ann@example.com", "nope"),
    ).rejects.toMatchObject({
      code: "invalid_credentials",
    });
  });

  it("reports that sign-up needs an email code when no session token comes back", async () => {
    let body: unknown;
    server.use(
      http.post(`${AUTH}/sign-up/email`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ token: null, user: { ...user, emailVerified: false } });
      }),
    );

    await expect(
      createNeonAuthAdapter(AUTH).signUp("ann@example.com", "secret-pw"),
    ).resolves.toEqual({
      verificationRequired: true,
    });
    expect(body).toMatchObject({ email: "ann@example.com", password: "secret-pw", name: "ann" });
  });

  it("verifies the email code through the email OTP endpoint", async () => {
    let body: unknown;
    server.use(
      http.post(`${AUTH}/email-otp/verify-email`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json({ status: true, token: "opaque", user });
      }),
    );

    await createNeonAuthAdapter(AUTH).verifyEmail("ann@example.com", "123456");
    expect(body).toEqual({ email: "ann@example.com", otp: "123456" });
  });

  it("maps a wrong code to invalid_code", async () => {
    server.use(
      http.post(`${AUTH}/email-otp/verify-email`, () =>
        HttpResponse.json({ code: "INVALID_OTP", message: "Invalid OTP" }, { status: 400 }),
      ),
    );

    await expect(
      createNeonAuthAdapter(AUTH).verifyEmail("ann@example.com", "000000"),
    ).rejects.toMatchObject({ code: "invalid_code" });
  });

  it("signs out and forgets the cached JWT", async () => {
    const calls = serveSession(inMinutes(15));
    server.use(http.post(`${AUTH}/sign-out`, () => HttpResponse.json({ success: true })));
    const auth = createNeonAuthAdapter(AUTH);

    await auth.getSession();
    await auth.signOut();
    await auth.getSession();

    expect(calls()).toBe(2);
  });

  it("without a base URL is signed out and refuses to sign in", async () => {
    const auth = createNeonAuthAdapter("");

    await expect(auth.getSession()).resolves.toBeNull();
    await expect(auth.signIn("a@b.c", "x")).rejects.toMatchObject({ code: "not_configured" });
  });
});

describe("helpers", () => {
  it("reads exp from a JWT and ignores garbage", () => {
    expect(jwtExpiresAt(jwt(1_900_000_000))).toBe(1_900_000_000_000);
    expect(jwtExpiresAt("not-a-jwt")).toBeNull();
  });

  it("maps rate limits and unknown errors", () => {
    expect(toAuthError({ status: 429 }).code).toBe("rate_limited");
    const unknown = toAuthError({ status: 500, message: "boom" });
    expect(unknown).toBeInstanceOf(AuthClientError);
    expect(unknown.code).toBe("unknown");
  });
});
