import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// Acceptance tests for DRO-103, written by the independent reviewer from the issue's criteria.

const WORK = {
  id: "work",
  name: "Work",
  parent_id: null,
  created_at: "2026-12-10T08:30:00Z",
  file_count: 0,
  size: 0,
};
const REFUSED = { title: "Conflict", status: 409, detail: "Not enough space left." };
const PROBLEM = { status: 409, headers: { "Content-Type": "application/problem+json" } };

let uploads: { name: string; parent_id?: string | null }[] = [];
let release: () => void = () => undefined;

const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [WORK], files: [] }),
  ),
  http.get("*/api/v1/folders/work", () =>
    HttpResponse.json({ breadcrumbs: [{ id: "work", name: "Work" }], folders: [], files: [] }),
  ),
  http.post("*/api/v1/uploads", async ({ request }) => {
    uploads.push((await request.json()) as (typeof uploads)[number]);
    // The first one waits, so the second is still in the queue when the person leaves the folder.
    if (uploads.length === 1)
      await new Promise<void>((resolve) => {
        release = resolve;
      });
    return HttpResponse.json(REFUSED, PROBLEM);
  }),
);
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterAll(() => {
  server.close();
});

beforeEach(async () => {
  window.scrollTo = vi.fn();
  uploads = [];
  sessionStorage.clear();
  localStorage.clear();
  const auth = createMockAuthAdapter(sessionStorage);
  setAuthAdapter(auth);
  await auth.signIn("ann@example.com", "password-1");
});
afterEach(() => {
  release();
  server.resetHandlers();
});

function open(path: string) {
  window.history.pushState({}, "", path);
  render(<App />);
  return userEvent.setup();
}

describe("folders", () => {
  it("get every file picked inside them, also after the person has left", async () => {
    const user = open("/folders/work");
    await screen.findByRole("heading", { level: 1, name: "Work" });
    await user.upload(screen.getByTestId("upload-input"), [
      new File(["a"], "a.txt"),
      new File(["b"], "b.txt"),
    ]);
    await waitFor(() => {
      expect(uploads).toHaveLength(1);
    });

    const crumbs = within(screen.getByRole("navigation", { name: "Breadcrumbs" }));
    await user.click(crumbs.getByRole("link", { name: "Files" }));
    await screen.findByRole("heading", { level: 1, name: "Files" });
    release();

    await waitFor(() => {
      expect(uploads.map(({ name, parent_id }) => [name, parent_id])).toEqual([
        ["a.txt", "work"],
        ["b.txt", "work"],
      ]);
    });
  });

  it("take no file that is picked at the top level after leaving one", async () => {
    const user = open("/folders/work");
    await user.click(await screen.findByRole("link", { name: "Files", current: false }));
    await screen.findByRole("heading", { level: 1, name: "Files" });
    await user.upload(screen.getByTestId("upload-input"), new File(["c"], "c.txt"));

    await waitFor(() => {
      expect(uploads).toHaveLength(1);
    });
    expect(uploads[0]?.parent_id ?? null).toBeNull();
  });
});
