import { cleanup, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http } from "msw/http";
import { describe, expect, it, vi } from "vitest";

import { AuthClientError, setAuthAdapter, type AuthAdapter } from "@/lib/auth";
import {
  createMockAuthAdapter,
  MOCK_CODE,
  MOCK_CODE_EXPIRED,
  MOCK_CODE_TOO_MANY_ATTEMPTS,
} from "@/lib/auth-mock";
import { ME, apiAnswer, fakeServer, problem } from "@/test/api";
import { openApp } from "@/test/app";

// An account whose sign-up is not finished at once (wrong codes, an expired code, a reload) can
// still get a new code and finish, from /sign-up or later from /sign-in (DRO-27 fix round 1).

const server = fakeServer();

const EMAIL = "cid@example.com";
const PASSWORD = "correct-horse";

/** /api/v1/me answers in turn (the last answer repeats). */
function serveMe(...answers: (() => Response)[]) {
  let calls = 0;
  server.use(
    http.get("*/api/v1/me", () => {
      calls += 1;
      const answer = answers[Math.min(calls, answers.length) - 1];
      return answer ? answer() : ok();
    }),
  );
}
const ok = () => apiAnswer("Me", { ...ME, email: EMAIL });
const verifyFirst = () => problem(403, "Verify your email address first.");

/** The dev mock on sessionStorage, with spies; a new one stands for a page reload. */
function mockAuth(overrides: Partial<AuthAdapter> = {}) {
  const auth = { ...createMockAuthAdapter(sessionStorage), ...overrides };
  const send = vi.spyOn(auth, "sendVerificationCode");
  setAuthAdapter(auth);
  return { send };
}

type User = ReturnType<typeof userEvent.setup>;

async function signUp(user: User) {
  await user.type(await screen.findByLabelText("Email"), EMAIL);
  await user.type(screen.getByLabelText("Password"), PASSWORD);
  await user.click(screen.getByRole("button", { name: "Sign up" }));
  await screen.findByRole("heading", { name: "Check your email" });
}

async function signIn(user: User) {
  await user.type(await screen.findByLabelText("Email"), EMAIL);
  await user.type(screen.getByLabelText("Password"), PASSWORD);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

async function enterCode(user: User, code: string) {
  const input = await screen.findByLabelText("Email code");
  await user.clear(input);
  await user.type(input, code);
  await user.click(screen.getByRole("button", { name: "Verify and sign in" }));
}

async function expectSignedIn() {
  expect(await screen.findByTestId("header-email")).toHaveTextContent(EMAIL);
  expect(window.location.pathname).toBe("/");
}

describe("email code recovery", () => {
  it("sends a new code from the sign-up code step and confirms it", async () => {
    const { send } = mockAuth();
    const user = openApp("/sign-up");
    await signUp(user);

    await user.click(screen.getByRole("button", { name: "Send a new code" }));

    expect(await screen.findByRole("status")).toHaveTextContent(`We sent a new code to ${EMAIL}.`);
    expect(send).toHaveBeenCalledExactlyOnceWith(EMAIL);
    expect(screen.getByTestId("resend-code")).toBeEnabled();
  });

  it("explains too many wrong codes, and a new code recovers", async () => {
    serveMe(ok);
    mockAuth();
    const user = openApp("/sign-up");
    await signUp(user);

    await enterCode(user, MOCK_CODE_TOO_MANY_ATTEMPTS);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Too many wrong codes, so this one no longer works. Send a new code.",
    );
    // The used-up code stays dead, even the right digits.
    await enterCode(user, MOCK_CODE);
    expect(await screen.findByRole("alert")).toHaveTextContent(/expired.*send a new code/i);

    await user.click(screen.getByRole("button", { name: "Send a new code" }));
    await screen.findByRole("status");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await enterCode(user, MOCK_CODE);

    await expectSignedIn();
  });

  it("explains an expired code, and a new code recovers", async () => {
    serveMe(ok);
    mockAuth();
    const user = openApp("/sign-up");
    await signUp(user);

    await enterCode(user, MOCK_CODE_EXPIRED);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That code has expired. Send a new code and enter it here.",
    );

    await user.click(screen.getByRole("button", { name: "Send a new code" }));
    await screen.findByRole("status");
    await enterCode(user, MOCK_CODE);

    await expectSignedIn();
  });

  it("does not send a used code again when only the step after it failed", async () => {
    serveMe(ok);
    const mock = createMockAuthAdapter(sessionStorage);
    const verifyEmail = vi.fn<AuthAdapter["verifyEmail"]>((email, code) =>
      mock.verifyEmail(email, code),
    );
    let isDown = false;
    mockAuth({
      verifyEmail,
      getSession: () => (isDown ? Promise.reject(new TypeError("Failed")) : mock.getSession()),
    });
    const user = openApp("/sign-up");
    await signUp(user);

    isDown = true;
    await enterCode(user, MOCK_CODE);
    expect(await screen.findByRole("alert")).toHaveTextContent(/could not reach the server/i);

    isDown = false;
    await user.click(screen.getByRole("button", { name: "Verify and sign in" }));
    await expectSignedIn();
    expect(verifyEmail).toHaveBeenCalledOnce();
  });

  it("shows a readable message when sending a new code is rate limited", async () => {
    mockAuth({
      sendVerificationCode: () =>
        Promise.reject(new AuthClientError("rate_limited", "Too many requests")),
    });
    const user = openApp("/sign-up");
    await signUp(user);

    await user.click(screen.getByRole("button", { name: "Send a new code" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Too many attempts. Wait a minute and try again.",
    );
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Send a new code" })).toBeEnabled();
  });

  it("asks an unverified account for a code on sign-in, then lands on /", async () => {
    serveMe(ok);
    mockAuth();
    // Sign up but never enter the code.
    let user = openApp("/sign-up");
    await signUp(user);

    // Reload: the code step and everything in memory are gone.
    cleanup();
    const { send } = mockAuth();
    user = openApp("/sign-in");
    await signIn(user);

    expect(await screen.findByRole("heading", { name: "Check your email" })).toBeInTheDocument();
    expect(screen.getByText(new RegExp(`not verified yet.*${EMAIL}`))).toBeInTheDocument();
    expect(screen.getByRole("form", { name: "Verify email" })).toBeInTheDocument();
    expect(send).toHaveBeenCalledExactlyOnceWith(EMAIL);
    expect(window.location.pathname).toBe("/sign-in");

    await enterCode(user, MOCK_CODE);

    await expectSignedIn();
  });

  it("asks for a code when the API says the email is not verified, then signs in", async () => {
    serveMe(verifyFirst, ok);
    const verifyEmail = vi.fn<AuthAdapter["verifyEmail"]>(() => Promise.resolve());
    const { send } = mockAuth({ verifyEmail });
    const user = openApp("/sign-in");

    await signIn(user);
    expect(await screen.findByRole("heading", { name: "Check your email" })).toBeInTheDocument();
    expect(sessionStorage.getItem("dbx-auth-mock-session")).toBeNull();
    expect(send).toHaveBeenCalledExactlyOnceWith(EMAIL);

    await enterCode(user, "424242");

    await expectSignedIn();
    expect(verifyEmail).toHaveBeenCalledWith(EMAIL, "424242");
  });

  it("still shows the code step when the first code cannot be sent", async () => {
    mockAuth();
    let user = openApp("/sign-up");
    await signUp(user);
    cleanup();
    mockAuth({
      sendVerificationCode: () =>
        Promise.reject(new AuthClientError("rate_limited", "Too many requests")),
    });
    user = openApp("/sign-in");

    await signIn(user);

    expect(await screen.findByRole("heading", { name: "Check your email" })).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(/wait a minute/i);
    expect(screen.getByRole("button", { name: "Send a new code" })).toBeEnabled();
  });

  it("names every control on the sign-in code step", async () => {
    mockAuth();
    let user = openApp("/sign-up");
    await signUp(user);
    cleanup();
    mockAuth();
    user = openApp("/sign-in");
    await signIn(user);
    await screen.findByRole("heading", { name: "Check your email" });

    for (const input of Array.from(document.querySelectorAll("input"))) {
      expect(input).toHaveAccessibleName();
      expect(input).toHaveAttribute("data-testid");
    }
    for (const button of screen.getAllByRole("button")) {
      expect(button).toHaveAccessibleName();
      expect(button).toHaveAttribute("data-testid");
    }
    expect(screen.getByTestId("sign-in-code")).toBeInTheDocument();
    expect(screen.getByTestId("sign-in-verify")).toBeInTheDocument();
  });
});
