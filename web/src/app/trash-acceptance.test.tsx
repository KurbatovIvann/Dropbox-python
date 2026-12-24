import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// Acceptance tests for DRO-108, written by the independent reviewer from the issue's criteria.

const PLAN = {
  id: "f1",
  name: "plan.pdf",
  size: 1024,
  content_type: "application/pdf",
  created_at: "2026-12-11T08:30:00Z",
  parent_id: null,
};

let trashed = false;
let calls: string[] = [];

const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: trashed ? [] : [PLAN] })),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [], files: trashed ? [] : [PLAN] }),
  ),
  http.get("*/api/v1/search", () =>
    HttpResponse.json({
      folders: [],
      items: trashed ? [] : [{ ...PLAN, path: [] }],
      total: trashed ? 0 : 1,
    }),
  ),
  http.get("*/api/v1/trash", () =>
    HttpResponse.json({
      items: trashed
        ? [
            {
              ...PLAN,
              kind: "file",
              file_count: 1,
              folder_name: null,
              trashed_at: new Date().toISOString(),
              delete_at: new Date(Date.now() + 30 * 86_400_000).toISOString(),
              deleting: false,
            },
          ]
        : [],
    }),
  ),
  http.post("*/api/v1/nodes/f1/:action", ({ params }) => {
    calls.push(String(params.action));
    trashed = params.action === "trash";
    if (trashed) return new HttpResponse(null, { status: 204 });
    return HttpResponse.json({ id: "f1", kind: "file", name: PLAN.name, parent_id: null });
  }),
  http.delete("*/api/v1/trash", () => {
    calls.push("empty");
    return HttpResponse.json({ more: false });
  }),
  http.delete("*/api/v1/trash/f1", () => {
    calls.push("delete");
    return HttpResponse.json({ more: false });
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
  trashed = false;
  calls = [];
  sessionStorage.clear();
  localStorage.clear();
  const auth = createMockAuthAdapter(sessionStorage);
  setAuthAdapter(auth);
  await auth.signIn("ann@example.com", "password-1");
});
afterEach(() => {
  vi.useRealTimers();
  server.resetHandlers();
});

function open(path: string) {
  window.history.pushState({}, "", path);
  render(<App />);
}

describe("trash", () => {
  it("deletes nothing when the person backs out of either question", async () => {
    trashed = true;
    const user = userEvent.setup();
    open("/trash");
    for (const name of ["Delete plan.pdf forever", "Empty trash"]) {
      await user.click(await screen.findByRole("button", { name }));
      await user.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    }
    expect(calls).toEqual([]);
    expect(screen.getByTestId("trash-row")).toHaveTextContent("plan.pdf");
  });

  it("keeps Undo within reach while the focus is on it, also for a found file", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    open("/search?q=plan");
    await user.click(await screen.findByRole("button", { name: "Actions for plan.pdf" }));
    await user.click(screen.getByRole("button", { name: "Move to trash" }));

    const undo = await screen.findByRole("button", { name: "Undo" });
    expect(screen.queryByTestId("file-row")).not.toBeInTheDocument();
    act(() => {
      undo.focus();
      vi.advanceTimersByTime(60_000);
    });
    expect(undo).toBeInTheDocument();
    await user.keyboard("{Enter}");

    expect(await screen.findByTestId("file-row")).toHaveTextContent("plan.pdf");
    expect(calls).toEqual(["trash", "restore"]);
    act(() => {
      vi.advanceTimersByTime(12_000);
    });
    await waitFor(() => {
      expect(screen.queryByTestId("notice")).not.toBeInTheDocument();
    });
  });
});
