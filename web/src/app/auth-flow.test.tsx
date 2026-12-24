import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";

import { apiFetch } from "@/lib/api";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter, MOCK_CODE } from "@/lib/auth-mock";
import { ANN, ME, apiAnswer, fakeServer, problem } from "@/test/api";
import { openApp } from "@/test/app";

const server = fakeServer();
const EMAIL = ANN;

/** /api/v1/me answers as the backend does for a user it accepts (or refuses). */
function serveMe(answer: "ok" | "refused" | "unauthorized") {
  const seen: (string | null)[] = [];
  server.use(
    http.get("*/api/v1/me", ({ request }) => {
      seen.push(request.headers.get("Authorization"));
      if (answer === "refused")
        return problem(429, "Too many new accounts today. Try again tomorrow.");
      if (answer === "unauthorized") return problem(401, "Session expired or invalid.");
      return apiAnswer("Me", { ...ME, email: EMAIL });
    }),
  );
  return seen;
}

async function signInWith(user: ReturnType<typeof userEvent.setup>, password: string) {
  await user.type(await screen.findByLabelText("Email"), EMAIL);
  await user.type(screen.getByLabelText("Password"), password);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
}

describe("auth flow", () => {
  beforeEach(() => {
    setAuthAdapter(createMockAuthAdapter(sessionStorage));
  });

  it("sends an anonymous visitor from / to /sign-in", async () => {
    openApp("/");

    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/sign-in");
  });

  it("signs in and shows the email and Sign out in the header", async () => {
    const seen = serveMe("ok");
    const user = openApp("/sign-in");

    await signInWith(user, "correct-horse");

    expect(await screen.findByTestId("header-email")).toHaveTextContent(EMAIL);
    expect(screen.getByRole("button", { name: "Sign out" })).toBeInTheDocument();
    expect(window.location.pathname).toBe("/");
    expect(seen).toEqual([`Bearer mock.${EMAIL}`]);
  });

  it("shows an inline error for wrong credentials", async () => {
    const user = openApp("/sign-in");

    await signInWith(user, "wrong-password");

    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong email or password.");
    expect(window.location.pathname).toBe("/sign-in");
  });

  it("shows why the API refused a new account and stays signed out", async () => {
    serveMe("refused");
    const user = openApp("/sign-in");

    await signInWith(user, "correct-horse");

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Too many new accounts today. Try again tomorrow.",
    );
    expect(window.location.pathname).toBe("/sign-in");
    expect(sessionStorage.length).toBe(0);
  });

  it("signs up with an email code and lands on / signed in", async () => {
    serveMe("ok");
    const user = openApp("/sign-up");

    await user.type(await screen.findByLabelText("Email"), EMAIL);
    await user.type(screen.getByLabelText("Password"), "correct-horse");
    await user.click(screen.getByRole("button", { name: "Sign up" }));

    const code = await screen.findByLabelText("Email code");
    expect(code).toHaveValue("");
    await user.type(code, "000000");
    await user.click(screen.getByRole("button", { name: "Verify and sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("That code is wrong or expired.");

    await user.clear(code);
    await user.type(code, MOCK_CODE);
    await user.click(screen.getByRole("button", { name: "Verify and sign in" }));

    expect(await screen.findByTestId("header-email")).toHaveTextContent(EMAIL);
    expect(window.location.pathname).toBe("/");
  });

  it("signs out from the header", async () => {
    sessionStorage.setItem("dbx-auth-mock-session", EMAIL);
    const user = openApp("/");

    await user.click(await screen.findByRole("button", { name: "Sign out" }));

    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(sessionStorage.length).toBe(0);
  });

  it("sends a signed-in user away from /sign-in", async () => {
    sessionStorage.setItem("dbx-auth-mock-session", EMAIL);
    openApp("/sign-in");

    expect(await screen.findByTestId("header-email")).toHaveTextContent(EMAIL);
    expect(window.location.pathname).toBe("/");
  });

  it("returns to /sign-in when the API rejects the refreshed token too", async () => {
    const seen = serveMe("unauthorized");
    sessionStorage.setItem("dbx-auth-mock-session", EMAIL);
    // Not "/": that page asks for /me itself, and only the request below is counted.
    openApp("/recent");
    await screen.findByTestId("header-email");

    await act(() => apiFetch("/me"));

    expect(seen).toHaveLength(2);
    await waitFor(() => {
      expect(window.location.pathname).toBe("/sign-in");
    });
    expect(screen.queryByTestId("header-email")).not.toBeInTheDocument();
  });
});
