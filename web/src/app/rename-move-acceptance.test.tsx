import { screen, waitFor, within } from "@testing-library/react";
import { http } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";

import { apiAnswer, fakeFile, fakeFolder, fakeServer, getMe } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// Acceptance tests for DRO-104, written by the independent reviewer: the menu outside of Files,
// where the item lies in a folder that the page does not show.

const WORK = fakeFolder("work", "Work", { file_count: 1, size: 1024 });
const START = fakeFile("plan.pdf", {
  id: "f1",
  content_type: "application/pdf",
  created_at: "2026-12-11T08:30:00Z",
  parent_id: "work",
});

let file = START;
let changes: unknown[] = [];

fakeServer(
  getMe(),
  http.get("*/api/v1/files", () => apiAnswer("FileList", { items: [file] })),
  http.get("*/api/v1/search", () =>
    apiAnswer("SearchResults", {
      folders: [],
      items: [{ ...file, path: file.parent_id ? [{ id: "work", name: "Work" }] : [] }],
      total: 1,
    }),
  ),
  http.get("*/api/v1/folders/root", () =>
    apiAnswer("FolderContentsOut", { breadcrumbs: [], folders: [WORK], files: [] }),
  ),
  http.patch("*/api/v1/nodes/f1", async ({ request }) => {
    const change = (await request.json()) as Partial<typeof START>;
    changes.push(change);
    file = { ...file, ...change };
    return apiAnswer("NodeOut", { id: "f1", kind: "file", name: file.name, parent_id: null });
  }),
);
startSignedIn();

beforeEach(() => {
  file = START;
  changes = [];
});

describe("the menu of an item", () => {
  it("moves a found file out of its folder, and the result shows the new place", async () => {
    const user = openApp("/search?q=plan");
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
    const user = openApp("/recent");
    await user.click(await screen.findByRole("button", { name: "Actions for plan.pdf" }));
    await user.click(screen.getByRole("button", { name: "Rename" }));
    await user.keyboard("budget{Enter}");

    expect(await screen.findByRole("button", { name: "Actions for budget.pdf" })).toHaveFocus();
    expect(changes).toEqual([{ name: "budget.pdf" }]);
  });
});
