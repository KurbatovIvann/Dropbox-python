import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// Acceptance tests for DRO-104, written by the independent reviewer: the menu outside of Files,
// where the item lies in a folder that the page does not show.

const WORK = {
  id: "work",
  name: "Work",
  parent_id: null,
  created_at: "2026-12-10T08:30:00Z",
  file_count: 1,
  size: 1024,
};
const START = {
  id: "f1",
  name: "plan.pdf",
  size: 1024,
  content_type: "application/pdf",
  created_at: "2026-12-11T08:30:00Z",
  parent_id: "work" as string | null,
};

let file = START;
let changes: unknown[] = [];

const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [file] })),
  http.get("*/api/v1/search", () =>
    HttpResponse.json({
      folders: [],
      items: [{ ...file, path: file.parent_id ? [{ id: "work", name: "Work" }] : [] }],
      total: 1,
    }),
  ),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [WORK], files: [] }),
  ),
  http.patch("*/api/v1/nodes/f1", async ({ request }) => {
    const change = (await request.json()) as Partial<typeof START>;
    changes.push(change);
    file = { ...file, ...change };
    return HttpResponse.json({ id: "f1", kind: "file", name: file.name, parent_id: null });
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
  file = START;
  changes = [];
  sessionStorage.clear();
  localStorage.clear();
  const auth = createMockAuthAdapter(sessionStorage);
  setAuthAdapter(auth);
  await auth.signIn("ann@example.com", "password-1");
});
afterEach(() => {
  server.resetHandlers();
});

function open(path: string) {
  window.history.pushState({}, "", path);
  render(<App />);
  return userEvent.setup();
}

describe("the menu of an item", () => {
  it("moves a found file out of its folder, and the result shows the new place", async () => {
    const user = open("/search?q=plan");
    expect(await screen.findByTestId("file-row")).toHaveTextContent("Work");
    await user.click(screen.getByRole("button", { name: "Actions for plan.pdf" }));
    await user.click(screen.getByRole("button", { name: "Move to folder" }));
    const dialog = within(screen.getByRole("dialog", { name: "Move to a folder" }));
    await user.click(dialog.getByRole("radio", { name: "Files" }));
    await user.click(dialog.getByRole("button", { name: "Move here" }));

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    // An explicit null: without the field, the API would not move it to the top level.
    expect(changes).toEqual([{ parent_id: null }]);
    expect(screen.getByTestId("file-row")).not.toHaveTextContent("Work");
  });

  it("renames in Recent, sending the name only", async () => {
    const user = open("/recent");
    await user.click(await screen.findByRole("button", { name: "Actions for plan.pdf" }));
    await user.click(screen.getByRole("button", { name: "Rename" }));
    await user.keyboard("budget{Enter}");

    expect(await screen.findByRole("button", { name: "Actions for budget.pdf" })).toHaveFocus();
    expect(changes).toEqual([{ name: "budget.pdf" }]);
  });
});
