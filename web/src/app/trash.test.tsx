import { screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";

import type { FileItem, Schemas } from "@/lib/api";
import { apiAnswer, fakeFile, fakeServer, getFiles, getMe, problem } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// DRO-108: moving to trash with undo, and the trash page, through the whole app.

type TrashedItem = Schemas["TrashedOut"];
const DAY = 24 * 60 * 60 * 1000;
const NOTES: FileItem = fakeFile("notes.txt", {
  id: "notes",
  content_type: "text/plain",
  created_at: "2026-12-11T08:30:00Z",
});
const trashed = (more: Partial<TrashedItem> = {}): TrashedItem => ({
  id: "notes",
  kind: "file",
  name: "notes.txt",
  content_type: "text/plain",
  file_count: 1,
  size: 1024,
  parent_id: null,
  folder_name: null,
  trashed_at: new Date().toISOString(),
  delete_at: new Date(Date.now() + 30 * DAY - 1000).toISOString(),
  deleting: false,
  ...more,
});
const SHOTS = trashed({
  id: "shots",
  kind: "folder",
  name: "Blurry shots",
  file_count: 7,
  size: 2048,
  folder_name: "Photos",
  delete_at: new Date(Date.now() + 2.5 * DAY).toISOString(),
});

let files: FileItem[] = [];
let trash: TrashedItem[] = [];
let calls: string[] = [];

const server = fakeServer(
  getMe(),
  ...getFiles(() => files),
  http.get("*/api/v1/trash", () => apiAnswer("TrashList", { items: trash })),
  http.post("*/api/v1/nodes/:id/trash", ({ params }) => {
    calls.push(`trash ${String(params.id)}`);
    files = files.filter((file) => file.id !== params.id);
    trash = [trashed(), ...trash];
    return new HttpResponse(null, { status: 204 });
  }),
  http.post("*/api/v1/nodes/:id/restore", ({ params }) => {
    calls.push(`restore ${String(params.id)}`);
    const item = trash.find(({ id }) => id === params.id);
    trash = trash.filter(({ id }) => id !== params.id);
    if (params.id === NOTES.id) files = [NOTES, ...files];
    return apiAnswer("NodeOut", {
      id: String(params.id),
      kind: "file",
      name: item?.name ?? "",
      parent_id: null,
    });
  }),
  http.delete("*/api/v1/trash/:id", ({ params }) => {
    calls.push(`delete ${String(params.id)}`);
    trash = trash.filter(({ id }) => id !== params.id);
    return apiAnswer("PurgeResult", { more: false });
  }),
  http.delete("*/api/v1/trash", () => {
    calls.push("empty");
    // In portions of one, to see the page ask for the rest.
    trash = trash.slice(1);
    return apiAnswer("PurgeResult", { more: trash.length > 0 });
  }),
);
startSignedIn();

beforeEach(() => {
  files = [NOTES];
  trash = [];
  calls = [];
});

async function moveToTrash() {
  const user = openApp("/");
  await user.click(await screen.findByRole("button", { name: "Actions for notes.txt" }));
  await user.click(screen.getByRole("button", { name: "Move to trash" }));
  return user;
}

async function row(name: string) {
  const all = await screen.findAllByTestId("trash-row");
  const found = all.find((item) => within(item).queryByText(name));
  if (!found) throw new Error(`No row for ${name}`);
  return within(found);
}

describe("move to trash", () => {
  it("takes the file off the list without a question, and Undo brings it back", async () => {
    const user = await moveToTrash();

    const notice = await screen.findByTestId("notice");
    expect(notice).toHaveTextContent("“notes.txt” is in trash.");
    expect(screen.queryByTestId("file-row")).not.toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveFocus();
    });

    await user.click(within(notice).getByRole("button", { name: "Undo" }));
    expect(await screen.findByTestId("file-row")).toHaveTextContent("notes.txt");
    expect(await screen.findByText("“notes.txt” is back.")).toBeInTheDocument();
    expect(calls).toEqual(["trash notes", "restore notes"]);
  });

  it("says why it failed and keeps the file", async () => {
    server.use(http.post("*/api/v1/nodes/:id/trash", () => problem(404, "No such item.")));
    await moveToTrash();
    expect(await screen.findByTestId("notice")).toHaveTextContent(
      "Could not move “notes.txt” to trash. No such item.",
    );
    expect(screen.getByTestId("file-row")).toBeInTheDocument();
  });

  it("keeps Undo of the first file when a second one follows it", async () => {
    files = [NOTES, fakeFile("plan.txt")];
    const user = await moveToTrash();
    await screen.findByText("“notes.txt” is in trash.");
    await user.click(await screen.findByRole("button", { name: "Actions for plan.txt" }));
    await user.click(screen.getByRole("button", { name: "Move to trash" }));
    await screen.findByText("“plan.txt” is in trash.");

    const [first, second] = screen.getAllByTestId("notice");
    if (!first || !second) throw new Error("Two notices expected");
    expect(second).toHaveTextContent("“plan.txt” is in trash.");
    await user.click(within(first).getByRole("button", { name: "Undo" }));

    expect(await screen.findByText("“notes.txt” is back.")).toBeVisible();
    expect(calls).toEqual(["trash notes", "trash plan.txt", "restore notes"]);
    // Only the notice of the restored file has changed.
    expect(first).not.toBeInTheDocument();
    expect(second).toBeInTheDocument();
  });

  it("says why Undo failed", async () => {
    server.use(
      http.post("*/api/v1/nodes/:id/restore", () => problem(409, "It is being deleted forever.")),
    );
    const user = await moveToTrash();
    await user.click(await screen.findByRole("button", { name: "Undo" }));
    expect(await screen.findByText(/Could not restore/)).toHaveTextContent(
      "It is being deleted forever.",
    );
  });
});

describe("trash page", () => {
  it("says where items came from, their size and the days left", async () => {
    trash = [trashed(), SHOTS];
    openApp("/trash");
    const file = await row("notes.txt");
    expect(file.getByText("From Files")).toBeInTheDocument();
    expect(file.getByText("1.0 KB")).toBeInTheDocument();
    expect(file.getByText("30 days")).toBeInTheDocument();
    const folder = await row("Blurry shots");
    expect(folder.getByText("From Photos, 7 files")).toBeInTheDocument();
    expect(folder.getByText("3 days")).toBeInTheDocument();
    expect(screen.getByTestId("trash-summary")).toHaveTextContent("2 items, 3.0 KB.");
  });

  it("restores an item and says where it is now", async () => {
    trash = [SHOTS];
    const user = openApp("/trash");
    await user.click(await screen.findByRole("button", { name: "Restore Blurry shots" }));
    expect(await screen.findByText("“Blurry shots” is back in Files.")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Trash is empty" })).toBeInTheDocument();
  });

  it("asks before it deletes an item forever", async () => {
    trash = [trashed(), SHOTS];
    const user = openApp("/trash");
    const remove = await screen.findByRole("button", { name: "Delete notes.txt forever" });
    await user.click(remove);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(calls).toEqual([]);
    expect(remove).toHaveFocus();

    await user.click(remove);
    await user.click(screen.getByRole("button", { name: "Delete forever" }));
    await waitFor(() => {
      expect(screen.getAllByTestId("trash-row")).toHaveLength(1);
    });
    expect(calls).toEqual(["delete notes"]);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("empties the trash after a question, until nothing is left", async () => {
    trash = [trashed(), SHOTS];
    const user = openApp("/trash");
    await user.click(await screen.findByRole("button", { name: "Empty trash" }));
    const dialog = within(screen.getByRole("dialog", { name: "Empty trash?" }));
    expect(dialog.getByText(/All 2 items in trash will be gone/)).toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "Delete forever" }));
    expect(await screen.findByRole("heading", { name: "Trash is empty" })).toBeInTheDocument();
    expect(calls).toEqual(["empty", "empty"]);
  });

  it("offers no Cancel once the deletion runs", async () => {
    trash = [SHOTS];
    let finish: () => void = () => undefined;
    server.use(
      http.delete("*/api/v1/trash", async () => {
        await new Promise<void>((resolve) => (finish = resolve));
        trash = [];
        return apiAnswer("PurgeResult", { more: false });
      }),
    );
    const user = openApp("/trash");
    await user.click(await screen.findByRole("button", { name: "Empty trash" }));
    const dialog = within(screen.getByRole("dialog"));
    expect(dialog.getByText(/The item in trash.*bring it back/)).toBeInTheDocument();
    await user.click(dialog.getByRole("button", { name: "Delete forever" }));
    expect(await dialog.findByRole("button", { name: "Close" })).toBeInTheDocument();
    expect(dialog.queryByRole("button", { name: "Cancel" })).not.toBeInTheDocument();
    finish();
    expect(await screen.findByRole("heading", { name: "Trash is empty" })).toBeInTheDocument();
  });

  it("shows why deleting failed, and what is left cannot be restored", async () => {
    trash = [SHOTS];
    server.use(
      http.delete("*/api/v1/trash/:id", () => {
        trash = [{ ...SHOTS, deleting: true }];
        return problem(503, "Some files could not be deleted. Try again.");
      }),
    );
    const user = openApp("/trash");
    await user.click(await screen.findByRole("button", { name: "Delete Blurry shots forever" }));
    await user.click(screen.getByRole("button", { name: "Delete forever" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Some files could not be deleted.");
    await waitFor(() => {
      expect(screen.queryByTestId("trash-restore")).not.toBeInTheDocument();
    });
    expect(screen.getByRole("dialog")).toBeInTheDocument();
  });

  it("offers a retry when it cannot load", async () => {
    server.use(http.get("*/api/v1/trash", () => problem(404, "Out of order."), { once: true }));
    const user = openApp("/trash");
    await user.click(await screen.findByTestId("trash-retry"));
    expect(await screen.findByRole("heading", { name: "Trash is empty" })).toBeInTheDocument();
  });
});
