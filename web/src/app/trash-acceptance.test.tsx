import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { apiAnswer, fakeFile, fakeServer, getFiles, getMe } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// Acceptance tests for DRO-108, written by the independent reviewer from the issue's criteria.

const PLAN = fakeFile("plan.pdf", {
  id: "f1",
  content_type: "application/pdf",
  created_at: "2026-12-11T08:30:00Z",
});

let trashed = false;
let calls: string[] = [];

fakeServer(
  getMe(),
  ...getFiles(() => (trashed ? [] : [PLAN])),
  http.get("*/api/v1/search", () =>
    apiAnswer("SearchResults", {
      folders: [],
      items: trashed ? [] : [{ ...PLAN, path: [] }],
      total: trashed ? 0 : 1,
    }),
  ),
  http.get("*/api/v1/trash", () =>
    apiAnswer("TrashList", {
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
    return apiAnswer("NodeOut", { id: "f1", kind: "file", name: PLAN.name, parent_id: null });
  }),
  http.delete("*/api/v1/trash", () => {
    calls.push("empty");
    return apiAnswer("PurgeResult", { more: false });
  }),
  http.delete("*/api/v1/trash/f1", () => {
    calls.push("delete");
    return apiAnswer("PurgeResult", { more: false });
  }),
);
startSignedIn();

beforeEach(() => {
  trashed = false;
  calls = [];
});
afterEach(() => {
  vi.useRealTimers();
});

describe("trash", () => {
  it("deletes nothing when the person backs out of either question", async () => {
    trashed = true;
    const user = userEvent.setup();
    openApp("/trash");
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
    openApp("/search?q=plan");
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
