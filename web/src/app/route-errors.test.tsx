import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

let links: unknown[] = [];
const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [], files: [] }),
  ),
  http.get("*/api/v1/links", () => HttpResponse.json({ items: links })),
);
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterAll(() => {
  server.close();
});

beforeEach(async () => {
  window.scrollTo = vi.fn();
  sessionStorage.clear();
  localStorage.clear();
  const auth = createMockAuthAdapter(sessionStorage);
  setAuthAdapter(auth);
  await auth.signIn("ann@example.com", "password-1");
});
afterEach(() => {
  vi.restoreAllMocks();
});

function open(path: string) {
  window.history.pushState({}, "", path);
  render(<App />);
  return userEvent.setup();
}

describe("a page that cannot be shown", () => {
  it("says so inside the app, and works again once what broke it is gone", async () => {
    // React reports the error that the page below throws on purpose.
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    links = [null];
    const user = open("/links");

    await screen.findByRole("heading", { level: 1, name: "Something went wrong" });
    expect(screen.getByRole("navigation", { name: "Library" })).toBeInTheDocument();

    links = [];
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "No shared links" })).toBeInTheDocument();
  });
});

describe("an address without a page", () => {
  it("says so and leads to Files", async () => {
    const user = open("/no-such-page");

    await screen.findByRole("heading", { level: 1, name: "Page not found" });
    await user.click(screen.getByRole("link", { name: "Go to Files" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Files" })).toBeInTheDocument();
  });
});
