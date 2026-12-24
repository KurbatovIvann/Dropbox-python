import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { FileItem, FolderItem } from "@/lib/api";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-104: the menu of a file or a folder, renaming and moving, through the whole app.

const folder = (id: string, name: string, parent_id: string | null = null): FolderItem => ({
  id,
  name,
  parent_id,
  created_at: "2026-12-10T08:30:00Z",
  file_count: 0,
  size: 0,
});
const PLAN: FileItem = {
  id: "plan",
  name: "plan.v2.pdf",
  size: 1024,
  content_type: "application/pdf",
  created_at: "2026-12-11T08:30:00Z",
  parent_id: null,
};

let folders: FolderItem[] = [];
let files: FileItem[] = [];
let changes: unknown[] = [];

const refuse = (detail: string) =>
  HttpResponse.json(
    { title: "Conflict", status: 409, detail },
    { status: 409, headers: { "Content-Type": "application/problem+json" } },
  );

const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: files })),
  http.get("*/api/v1/search", () =>
    HttpResponse.json({
      folders: [],
      items: files.map((file) => ({ ...file, path: [] })),
      total: files.length,
    }),
  ),
  http.get("*/api/v1/folders/:id", ({ params }) => {
    const id = params.id === "root" ? null : String(params.id);
    const breadcrumbs: { id: string; name: string }[] = [];
    let step = folders.find((item) => item.id === id);
    while (step) {
      const { id: stepId, name, parent_id } = step;
      breadcrumbs.unshift({ id: stepId, name });
      step = folders.find((item) => item.id === parent_id);
    }
    return HttpResponse.json({
      breadcrumbs,
      folders: folders.filter((item) => item.parent_id === id),
      files: files.filter((item) => item.parent_id === id),
    });
  }),
  http.post("*/api/v1/folders", async ({ request }) => {
    const { name, parent_id } = (await request.json()) as FolderItem;
    const created = folder(`new-${name}`, name, parent_id);
    folders = [...folders, created];
    return HttpResponse.json(created, { status: 201 });
  }),
  http.patch("*/api/v1/nodes/:id", async ({ params, request }) => {
    const change = (await request.json()) as Partial<FileItem>;
    changes.push({ id: params.id, ...change });
    if (change.name === "Taken") return refuse("A folder with this name already exists here.");
    files = files.map((item) => (item.id === params.id ? { ...item, ...change } : item));
    folders = folders.map((item) =>
      item.id === params.id ? { ...item, ...(change as Partial<FolderItem>) } : item,
    );
    return HttpResponse.json({ id: params.id, kind: "file", name: "", parent_id: null });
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
  folders = [folder("work", "Work"), folder("photos", "Photos"), folder("y26", "2026", "work")];
  files = [PLAN];
  changes = [];
  sessionStorage.clear();
  localStorage.clear();
  const auth = createMockAuthAdapter(sessionStorage);
  setAuthAdapter(auth);
  await auth.signIn("ann@example.com", "password-1");
});
afterEach(() => {
  server.resetHandlers();
  window.history.pushState({}, "", "/");
});

async function openMenu(name: string, path = "/") {
  window.history.pushState({}, "", path);
  render(<App />);
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: `Actions for ${name}` }));
  return user;
}

const folderIn = (name: string) => screen.findByRole("button", { name: `Folders in ${name}` });

describe("menu", () => {
  it.each(["/", "/recent", "/search?q=plan"])("is there for a file on %s", async (path) => {
    await openMenu(PLAN.name, path);
    const menu = within(screen.getByRole("dialog", { name: `Actions for ${PLAN.name}` }));
    expect(menu.getAllByRole("button").map((button) => button.textContent)).toEqual([
      "Details",
      "Download",
      "Share link",
      "Rename",
      "Move to folder",
      "Move to trash",
    ]);
  });
});

describe("rename", () => {
  it("starts with the name selected without its extension, and shows the new one", async () => {
    const user = await openMenu(PLAN.name);
    await user.click(screen.getByRole("button", { name: "Rename" }));
    const input = await screen.findByRole<HTMLInputElement>("textbox", { name: "Name" });
    expect([input.selectionStart, input.selectionEnd]).toEqual([0, "plan.v2".length]);

    await user.clear(input);
    await user.type(input, "final.pdf{Enter}");

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(changes).toEqual([{ id: "plan", name: "final.pdf" }]);
    expect(screen.getByTestId("file-row")).toHaveTextContent("final.pdf");
  });

  it("says why not in the dialog, and Cancel leaves the list as it was", async () => {
    const user = await openMenu("Work");
    await user.click(screen.getByRole("button", { name: "Rename" }));
    const dialog = within(await screen.findByRole("dialog", { name: "Rename folder" }));
    await user.clear(dialog.getByRole("textbox"));
    await user.type(dialog.getByRole("textbox"), "Taken{Enter}");
    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "A folder with this name already exists here.",
    );

    await user.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Work" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Actions for Work" })).toHaveFocus();
  });

  it("asks the server for nothing when the name stays the same", async () => {
    const user = await openMenu(PLAN.name);
    await user.click(screen.getByRole("button", { name: "Rename" }));
    await screen.findByRole("textbox", { name: "Name" });
    await user.keyboard("{Enter}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(changes).toEqual([]);
  });
});

describe("move", () => {
  it("goes to a folder deeper in the tree", async () => {
    const user = await openMenu(PLAN.name);
    await user.click(screen.getByRole("button", { name: "Move to folder" }));
    // It is in Files already.
    expect(await screen.findByRole("button", { name: "Move here" })).toBeDisabled();
    await user.click(await folderIn("Work"));
    await user.click(await screen.findByRole("radio", { name: "2026" }));
    await user.click(screen.getByRole("button", { name: "Move here" }));

    await waitFor(() => {
      expect(screen.queryByTestId("file-row")).not.toBeInTheDocument();
    });
    expect(changes).toEqual([{ id: "plan", parent_id: "y26" }]);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("goes back to the top level", async () => {
    files = [{ ...PLAN, parent_id: "work" }];
    const user = await openMenu(PLAN.name, "/folders/work");
    await user.click(screen.getByRole("button", { name: "Move to folder" }));
    await user.click(await screen.findByRole("radio", { name: "Files" }));
    await user.click(screen.getByRole("button", { name: "Move here" }));
    await waitFor(() => {
      expect(changes).toEqual([{ id: "plan", parent_id: null }]);
    });
  });

  it("opens the tree down to where the file is now", async () => {
    files = [{ ...PLAN, parent_id: "y26" }];
    const user = await openMenu(PLAN.name, "/recent");
    await user.click(screen.getByRole("button", { name: "Move to folder" }));
    expect(await screen.findByRole("radio", { name: "2026" })).toBeChecked();
    // It can still be closed.
    await user.click(await folderIn("Work"));
    expect(screen.queryByRole("radio", { name: "2026" })).not.toBeInTheDocument();
  });

  it("does not offer a folder to itself", async () => {
    const user = await openMenu("Work");
    await user.click(screen.getByRole("button", { name: "Move to folder" }));
    expect(await screen.findByRole("radio", { name: "Photos" })).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: "Work" })).not.toBeInTheDocument();
  });

  it("creates a folder in place and picks it", async () => {
    const user = await openMenu(PLAN.name);
    await user.click(screen.getByRole("button", { name: "Move to folder" }));
    await user.click(await screen.findByRole("radio", { name: "Photos" }));
    const dialog = within(screen.getByRole("dialog", { name: "Move to a folder" }));
    await user.click(dialog.getByRole("button", { name: "New folder" }));
    await user.type(dialog.getByRole("textbox", { name: "Name" }), "Trips{Enter}");

    expect(await dialog.findByRole("radio", { name: "Trips" })).toBeChecked();
    await user.click(dialog.getByRole("button", { name: "Move here" }));
    await waitFor(() => {
      expect(changes).toEqual([{ id: "plan", parent_id: "new-Trips" }]);
    });
  });

  it("says why not and leaves the file where it was", async () => {
    server.use(http.patch("*/api/v1/nodes/:id", () => refuse("This folder is gone.")));
    const user = await openMenu(PLAN.name);
    await user.click(screen.getByRole("button", { name: "Move to folder" }));
    await user.click(await screen.findByRole("radio", { name: "Photos" }));
    await user.click(screen.getByRole("button", { name: "Move here" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This folder is gone.");
    expect(screen.getByTestId("file-row")).toHaveTextContent(PLAN.name);
  });
});
