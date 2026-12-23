import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { AuthClientError, setAuthAdapter, type AuthAdapter, type AuthSession } from "@/lib/auth";
import { createMockAuthAdapter, MOCK_CODE } from "@/lib/auth-mock";

import { App } from "./App";

// QA acceptance tests for DRO-27 (ADR-010), written from the "Done when" list and the spec "UI" /
// "Auth" sections. They complement auth-flow.test.tsx with the paths it does not walk.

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

const EMAIL = "bea@example.com";
const SESSION_KEY = "dbx-auth-mock-session";

function problem(status: number, detail: string) {
  return HttpResponse.json(
    { type: "about:blank", title: "Error", status, detail },
    { status, headers: { "Content-Type": "application/problem+json" } },
  );
}

/** Serve /api/v1/me with one answer per call (the last one repeats); records the bearer. */
function serveMe(...answers: (() => Response)[]) {
  const seen: (string | null)[] = [];
  server.use(
    http.get("*/api/v1/me", ({ request }) => {
      seen.push(request.headers.get("Authorization"));
      const answer = answers[Math.min(seen.length, answers.length) - 1];
      return answer ? answer() : HttpResponse.json({ id: "x", email: EMAIL });
    }),
  );
  return seen;
}
const ok = () => HttpResponse.json({ id: `mock-${EMAIL}`, email: EMAIL });

function renderAt(path: string) {
  window.history.pushState({}, "", path);
  render(<App />);
  return userEvent.setup();
}

type User = ReturnType<typeof userEvent.setup>;

async function fillSignIn(user: User, password: string) {
  await user.type(await screen.findByLabelText("Email"), EMAIL);
  await user.type(screen.getByLabelText("Password"), password);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

async function fillSignUp(user: User) {
  await user.type(await screen.findByLabelText("Email"), EMAIL);
  await user.type(screen.getByLabelText("Password"), "correct-horse");
  await user.click(screen.getByRole("button", { name: "Sign up" }));
}

/** Every input, button and link in the page has an accessible name, or at least a data-testid. */
function expectEveryControlNamed() {
  const controls = [
    ...screen.queryAllByRole("textbox"),
    ...screen.queryAllByRole("button"),
    ...screen.queryAllByRole("link"),
    ...Array.from(document.querySelectorAll<HTMLInputElement>("input")),
  ];
  expect(controls.length).toBeGreaterThan(0);
  for (const control of controls) {
    expect(control).toHaveAccessibleName();
  }
  for (const input of Array.from(document.querySelectorAll("input"))) {
    expect(input.labels?.length ?? 0).toBeGreaterThan(0);
    expect(input).toHaveAttribute("data-testid");
  }
}

/** A Neon-Auth-like adapter with a session store; the methods can be overridden per test. */
function customAdapter(overrides: Partial<AuthAdapter> = {}) {
  let session: AuthSession | null = null;
  const signInAs = () => {
    session = { user: { id: "u-1", email: EMAIL }, token: "jwt-custom" };
  };
  const mocks = {
    signIn: vi.fn<AuthAdapter["signIn"]>(() => {
      signInAs();
      return Promise.resolve();
    }),
    verifyEmail: vi.fn<AuthAdapter["verifyEmail"]>(() => Promise.resolve()),
  };
  setAuthAdapter({
    getSession: () => Promise.resolve(session),
    signIn: mocks.signIn,
    signUp: () => Promise.resolve({ verificationRequired: true }),
    verifyEmail: mocks.verifyEmail,
    sendVerificationCode: () => Promise.resolve(),
    signOut: () => {
      session = null;
      return Promise.resolve();
    },
    ...overrides,
  });
  return { mocks, signInAs };
}

describe("DRO-27 acceptance", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
    sessionStorage.clear();
    setAuthAdapter(createMockAuthAdapter(sessionStorage));
  });

  describe("anonymous visitor", () => {
    it("is redirected from / to /sign-in and sees no header", async () => {
      renderAt("/");

      expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
      expect(window.location.pathname).toBe("/sign-in");
      expect(screen.queryByTestId("header-email")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Sign out" })).not.toBeInTheDocument();
    });

    it("is redirected again after signing out and opening / once more", async () => {
      sessionStorage.setItem(SESSION_KEY, EMAIL);
      const user = renderAt("/");
      await user.click(await screen.findByRole("button", { name: "Sign out" }));
      await screen.findByRole("heading", { name: "Sign in" });

      window.history.pushState({}, "", "/");
      window.dispatchEvent(new PopStateEvent("popstate"));

      await waitFor(() => {
        expect(window.location.pathname).toBe("/sign-in");
      });
      expect(screen.queryByTestId("header-email")).not.toBeInTheDocument();
    });

    it("can move between /sign-in and /sign-up by the links", async () => {
      const user = renderAt("/sign-in");

      await user.click(await screen.findByRole("link", { name: "Sign up" }));
      expect(await screen.findByRole("heading", { name: "Create an account" })).toBeInTheDocument();
      expect(window.location.pathname).toBe("/sign-up");

      await user.click(screen.getByRole("link", { name: "Sign in" }));
      expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
      expect(window.location.pathname).toBe("/sign-in");
    });
  });

  describe("sign-in", () => {
    it("lands on / with the email in the header after valid credentials", async () => {
      const seen = serveMe(ok);
      const user = renderAt("/sign-in");

      await fillSignIn(user, "correct-horse");

      expect(await screen.findByTestId("header-email")).toHaveTextContent(EMAIL);
      expect(window.location.pathname).toBe("/");
      expect(seen.every((auth) => auth === `Bearer mock.${EMAIL}`)).toBe(true);
    });

    it("keeps the typed email and lets the person retry after wrong credentials", async () => {
      serveMe(ok);
      const user = renderAt("/sign-in");

      await fillSignIn(user, "wrong-password");
      expect(await screen.findByRole("alert")).toHaveTextContent("Wrong email or password.");
      expect(screen.getByLabelText("Email")).toHaveValue(EMAIL);
      expect(screen.getByRole("button", { name: "Sign in" })).toBeEnabled();

      const password = screen.getByLabelText("Password");
      await user.clear(password);
      await user.type(password, "correct-horse");
      await user.click(screen.getByRole("button", { name: "Sign in" }));

      expect(await screen.findByTestId("header-email")).toHaveTextContent(EMAIL);
      expect(window.location.pathname).toBe("/");
    });

    it("shows a 403 without a detail as a readable message", async () => {
      serveMe(() =>
        HttpResponse.json(
          { type: "about:blank", title: "Forbidden", status: 403 },
          { status: 403, headers: { "Content-Type": "application/problem+json" } },
        ),
      );
      const user = renderAt("/sign-in");

      await fillSignIn(user, "correct-horse");

      expect(await screen.findByRole("alert")).toHaveTextContent(/cannot sign in/i);
      expect(window.location.pathname).toBe("/sign-in");
      expect(sessionStorage.getItem(SESSION_KEY)).toBeNull();
      expect(screen.queryByTestId("header-email")).not.toBeInTheDocument();
    });

    it("refreshes once after a 401 and still lands on /", async () => {
      const seen = serveMe(() => problem(401, "Session expired or invalid."), ok);
      const user = renderAt("/sign-in");

      await fillSignIn(user, "correct-horse");

      expect(await screen.findByTestId("header-email")).toHaveTextContent(EMAIL);
      expect(window.location.pathname).toBe("/");
      expect(seen.slice(0, 2)).toEqual([`Bearer mock.${EMAIL}`, `Bearer mock.${EMAIL}`]);
    });

    it("shows an inline error and stays signed out when the API answers 401 twice", async () => {
      const seen = serveMe(() => problem(401, "Session expired or invalid."));
      const user = renderAt("/sign-in");

      await fillSignIn(user, "correct-horse");

      expect(await screen.findByRole("alert")).toHaveTextContent(/sign in again/i);
      expect(seen).toHaveLength(2);
      expect(window.location.pathname).toBe("/sign-in");
      expect(sessionStorage.getItem(SESSION_KEY)).toBeNull();
    });

    it("shows a readable error, not a crash, when the API cannot be reached", async () => {
      server.use(http.get("*/api/v1/me", () => HttpResponse.error()));
      const user = renderAt("/sign-in");

      await fillSignIn(user, "correct-horse");

      expect(await screen.findByRole("alert")).toHaveTextContent(/could not reach the server/i);
      expect(screen.getByRole("heading", { name: "Sign in" })).toBeInTheDocument();
      expect(window.location.pathname).toBe("/sign-in");
    });

    it("shows a readable error when Neon Auth itself fails", async () => {
      customAdapter({
        signIn: () => Promise.reject(new AuthClientError("rate_limited", "Too many requests")),
      });
      const user = renderAt("/sign-in");

      await fillSignIn(user, "correct-horse");

      expect(await screen.findByRole("alert")).toHaveTextContent(/too many attempts/i);
      expect(window.location.pathname).toBe("/sign-in");
    });
  });

  describe("sign-up", () => {
    it("asks for the email code, then lands on / signed in", async () => {
      const seen = serveMe(ok);
      const user = renderAt("/sign-up");

      await fillSignUp(user);
      expect(await screen.findByRole("heading", { name: "Check your email" })).toBeInTheDocument();
      expect(screen.getByText(new RegExp(EMAIL))).toBeInTheDocument();
      await user.type(screen.getByLabelText("Email code"), MOCK_CODE);
      await user.click(screen.getByRole("button", { name: "Verify and sign in" }));

      expect(await screen.findByTestId("header-email")).toHaveTextContent(EMAIL);
      expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
      expect(window.location.pathname).toBe("/");
      expect(seen.length).toBeGreaterThan(0);
      expect(seen.every((auth) => auth === `Bearer mock.${EMAIL}`)).toBe(true);
    });

    it("signs in by itself when verification does not create a session", async () => {
      serveMe(ok);
      const { mocks } = customAdapter();
      const user = renderAt("/sign-up");

      await fillSignUp(user);
      await user.type(await screen.findByLabelText("Email code"), "654321");
      await user.click(screen.getByRole("button", { name: "Verify and sign in" }));

      expect(await screen.findByTestId("header-email")).toHaveTextContent(EMAIL);
      expect(window.location.pathname).toBe("/");
      expect(mocks.verifyEmail).toHaveBeenCalledWith(EMAIL, "654321");
      expect(mocks.signIn).toHaveBeenCalledWith(EMAIL, "correct-horse");
    });

    it("lands on / straight away when no email code is required", async () => {
      serveMe(ok);
      const { mocks, signInAs } = customAdapter({
        signUp: vi.fn(() => {
          signInAs();
          return Promise.resolve({ verificationRequired: false });
        }),
      });
      const user = renderAt("/sign-up");

      await fillSignUp(user);

      expect(await screen.findByTestId("header-email")).toHaveTextContent(EMAIL);
      expect(window.location.pathname).toBe("/");
      expect(mocks.verifyEmail).not.toHaveBeenCalled();
    });

    it("shows the API's refusal of a new account inline and stays signed out", async () => {
      serveMe(() => problem(429, "Too many new accounts today. Try again tomorrow."));
      const user = renderAt("/sign-up");

      await fillSignUp(user);
      await user.type(await screen.findByLabelText("Email code"), MOCK_CODE);
      await user.click(screen.getByRole("button", { name: "Verify and sign in" }));

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "Too many new accounts today. Try again tomorrow.",
      );
      expect(window.location.pathname).toBe("/sign-up");
      expect(sessionStorage.getItem(SESSION_KEY)).toBeNull();
      expect(screen.queryByTestId("header-email")).not.toBeInTheDocument();
    });

    it("shows an inline error when the account already exists", async () => {
      customAdapter({
        signUp: () => Promise.reject(new AuthClientError("user_exists", "User already exists")),
      });
      const user = renderAt("/sign-up");

      await fillSignUp(user);

      expect(await screen.findByRole("alert")).toHaveTextContent(/already exists/i);
      expect(screen.getByRole("heading", { name: "Create an account" })).toBeInTheDocument();
      expect(window.location.pathname).toBe("/sign-up");
    });
  });

  describe("signed-in user", () => {
    it("sees the header with the email and a Sign out button after a reload", async () => {
      sessionStorage.setItem(SESSION_KEY, EMAIL);
      renderAt("/");

      const header = await screen.findByRole("banner");
      expect(header).toHaveTextContent(EMAIL);
      expect(screen.getByTestId("header-email")).toHaveTextContent(EMAIL);
      expect(screen.getByRole("button", { name: "Sign out" })).toHaveAttribute(
        "data-testid",
        "sign-out-button",
      );
      expect(window.location.pathname).toBe("/");
    });

    it("is sent away from /sign-up to /", async () => {
      sessionStorage.setItem(SESSION_KEY, EMAIL);
      renderAt("/sign-up");

      expect(await screen.findByTestId("header-email")).toHaveTextContent(EMAIL);
      expect(window.location.pathname).toBe("/");
    });
  });

  describe("accessibility", () => {
    it("names every control on /sign-in, including the error", async () => {
      const user = renderAt("/sign-in");
      await screen.findByRole("heading", { name: "Sign in" });
      expect(screen.getByRole("form", { name: "Sign in" })).toBeInTheDocument();
      expectEveryControlNamed();

      await fillSignIn(user, "wrong-password");
      expect(await screen.findByRole("alert")).toHaveAttribute("data-testid", "sign-in-error");
    });

    it("names every control on both /sign-up steps", async () => {
      const user = renderAt("/sign-up");
      await screen.findByRole("heading", { name: "Create an account" });
      expect(screen.getByRole("form", { name: "Sign up" })).toBeInTheDocument();
      expectEveryControlNamed();

      await fillSignUp(user);
      await screen.findByRole("heading", { name: "Check your email" });
      expect(screen.getByRole("form", { name: "Verify email" })).toBeInTheDocument();
      expectEveryControlNamed();
    });

    it("names every control in the signed-in header", async () => {
      sessionStorage.setItem(SESSION_KEY, EMAIL);
      renderAt("/");
      await screen.findByTestId("header-email");

      expectEveryControlNamed();
    });
  });
});
