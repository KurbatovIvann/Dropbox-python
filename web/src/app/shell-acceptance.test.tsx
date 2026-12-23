import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// QA acceptance tests for DRO-97 (ADR-010): the signed-in shell, through the whole app.

const EMAIL = "ann@example.com";
const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: EMAIL })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [], files: [] }),
  ),
);
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterAll(() => {
  server.close();
});

async function openSignedIn() {
  setAuthAdapter(createMockAuthAdapter(sessionStorage));
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Files" });
}

describe("signed-in shell", () => {
  beforeEach(async () => {
    window.scrollTo = vi.fn();
    localStorage.clear();
    sessionStorage.clear();
    document.documentElement.classList.remove("dark");
    await createMockAuthAdapter(sessionStorage).signIn(EMAIL, "any-password");
    window.history.pushState({}, "", "/");
  });
  afterEach(() => {
    localStorage.clear();
    document.documentElement.classList.remove("dark");
  });

  it("has the logo, Files as the current page, the theme and the account", async () => {
    await openSignedIn();

    const header = screen.getByRole("banner");
    expect(within(header).getByRole("link", { name: "Komora" })).toHaveAttribute("href", "/");
    const library = within(header).getByRole("navigation", { name: "Library" });
    expect(within(library).getByRole("link", { name: "Files" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(within(header).getByRole("combobox", { name: "Theme" })).toBeInTheDocument();
    expect(within(header).getByTestId("header-email")).toHaveTextContent(EMAIL);
    expect(within(header).getByRole("button", { name: "Sign out" })).toBe(
      within(header).getByTestId("sign-out-button"),
    );
  });

  it("keeps the chosen theme when the app is opened again", async () => {
    await openSignedIn();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Theme" }), "Dark theme");
    expect(document.documentElement).toHaveClass("dark");

    cleanup();
    document.documentElement.classList.remove("dark");
    await openSignedIn();

    expect(screen.getByRole("combobox", { name: "Theme" })).toHaveValue("dark");
    expect(document.documentElement).toHaveClass("dark");
  });

  it("goes away on sign-out", async () => {
    await openSignedIn();
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));

    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByRole("banner")).not.toBeInTheDocument();
  });
});
