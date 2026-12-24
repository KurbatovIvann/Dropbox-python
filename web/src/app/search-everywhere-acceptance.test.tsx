import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// QA acceptance tests for DRO-123 (ADR-010): searching all folders from inside one of them.

const created_at = "2026-12-10T08:30:00Z";
const work = { id: "work", name: "Work" };
const file = (name: string) => ({
  id: name,
  name,
  size: 1024,
  content_type: null,
  created_at,
  path: [work],
});
const folder = { ...work, parent_id: null, created_at, file_count: 0, size: 0, path: [] };
let next: () => Response;

const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/folders/:id", ({ params }) =>
    HttpResponse.json({
      breadcrumbs: params.id === "root" ? [] : [work],
      folders: [],
      files: [],
    }),
  ),
  http.get("*/api/v1/search", ({ request }) =>
    new URL(request.url).searchParams.has("offset")
      ? next()
      : HttpResponse.json({ folders: [folder], items: [file("work 1.txt")], total: 3 }),
  ),
);
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterAll(() => {
  server.close();
});
beforeEach(async () => {
  window.scrollTo = vi.fn();
  localStorage.clear();
  sessionStorage.clear();
  next = () => HttpResponse.json({ folders: [], items: [file("work 2.txt")], total: 3 });
  const adapter = createMockAuthAdapter(sessionStorage);
  await adapter.signIn("ann@example.com", "any-password");
  setAuthAdapter(adapter);
});
afterEach(() => {
  window.history.pushState({}, "", "/");
});

async function searchFromWork() {
  window.history.pushState({}, "", "/folders/work");
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: "Work" });
  const user = userEvent.setup();
  await user.keyboard("{Control>}[KeyK]{/Control}");
  await user.keyboard("work{Enter}");
  await screen.findByTestId("folder-row");
  return user;
}

describe("searching all folders from inside one", () => {
  it("opens a found folder with an empty box, and Back returns to the results", async () => {
    const user = await searchFromWork();
    await user.click(within(screen.getByTestId("folder-row")).getByRole("link", { name: "Work" }));
    await screen.findByRole("heading", { level: 1, name: "Work" });
    expect(screen.getByRole("searchbox")).toHaveValue("");

    window.history.back();
    await screen.findByRole("heading", { level: 1, name: "Results" });
    expect(screen.getByRole("searchbox")).toHaveValue("work");
  });

  it("goes back to that folder when the box is cleared", async () => {
    const user = await searchFromWork();
    await user.clear(screen.getByRole("searchbox"));

    await screen.findByRole("heading", { level: 1, name: "Work" });
    expect(window.location.pathname).toBe("/folders/work");
  });

  it("keeps the results when the next page fails, and can try again", async () => {
    const good = next;
    next = () => HttpResponse.json({ title: "Unavailable", status: 503 }, { status: 503 });
    const user = await searchFromWork();
    await user.click(screen.getByRole("button", { name: "Show more" }));

    const alert = await screen.findByRole("alert", undefined, { timeout: 10_000 });
    expect(alert).toBeVisible();
    expect(screen.getByTestId("file-row")).toBeInTheDocument();

    next = good;
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Show more" })).toBeEnabled();
    });
    await user.click(screen.getByRole("button", { name: "Show more" }));
    await waitFor(() => {
      expect(screen.getAllByTestId("file-row")).toHaveLength(2);
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  }, 15_000);
});
