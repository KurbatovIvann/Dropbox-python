import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { FileItem, FolderItem } from "@/lib/api";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-103: folders through the whole app, because each has its own address.

const PROBLEM = { headers: { "Content-Type": "application/problem+json" } };
const folder = (id: string, name: string, parent_id: string | null = null): FolderItem => ({
  id,
  name,
  parent_id,
  created_at: "2026-12-10T08:30:00Z",
  file_count: 1,
  size: 2048,
});
const file = (name: string, parent_id: string | null = null): FileItem => ({
  id: name,
  name,
  size: 1024,
  content_type: name.endsWith(".png") ? "image/png" : "application/pdf",
  created_at: "2026-12-11T08:30:00Z",
  parent_id,
});

const START_FOLDERS = [
  folder("work", "Work"),
  folder("photos", "Photos"),
  folder("y26", "2026", "work"),
];
const START_FILES = [file("top.pdf"), file("plan.pdf", "y26"), file("sea.png", "photos")];
let folders: FolderItem[] = [];
let files: FileItem[] = [];
let uploadBody: unknown;

function trail(id: string | null): { id: string; name: string }[] {
  const found = folders.find((item) => item.id === id);
  return found ? [...trail(found.parent_id), { id: found.id, name: found.name }] : [];
}

const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: files })),
  http.get("*/api/v1/folders/:id", ({ params }) => {
    const id = params.id === "root" ? null : String(params.id);
    if (id && !folders.some((item) => item.id === id))
      return HttpResponse.json(
        { title: "Not Found", status: 404, detail: "Folder not found." },
        { status: 404, ...PROBLEM },
      );
    return HttpResponse.json({
      breadcrumbs: trail(id),
      folders: folders.filter((item) => item.parent_id === id),
      files: files.filter((item) => item.parent_id === id),
    });
  }),
  http.post("*/api/v1/folders", async ({ request }) => {
    const body = (await request.json()) as { name: string; parent_id: string | null };
    if (folders.some((item) => item.name === body.name && item.parent_id === body.parent_id))
      return HttpResponse.json(
        { title: "Conflict", status: 409, detail: "A folder with this name already exists here." },
        { status: 409, ...PROBLEM },
      );
    const created = {
      ...folder(`new-${body.name}`, body.name, body.parent_id),
      file_count: 0,
      size: 0,
    };
    folders.push(created);
    return HttpResponse.json(created, { status: 201 });
  }),
  http.post("*/api/v1/uploads", async ({ request }) => {
    uploadBody = await request.json();
    return HttpResponse.json(
      { title: "Conflict", status: 409, detail: "Not enough space left." },
      { status: 409, ...PROBLEM },
    );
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
  folders = [...START_FOLDERS];
  files = [...START_FILES];
  uploadBody = undefined;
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

const names = (testId: string) =>
  screen.getAllByTestId(testId).map((row) => within(row).getByRole("link").textContent);
const title = (name: string) => screen.findByRole("heading", { level: 1, name });

describe("folders", () => {
  it("come before the files, with how much is in them, in the list and in the grid", async () => {
    const user = open("/");
    await screen.findByTestId("files-table");

    expect(names("folder-row")).toEqual(["Work", "Photos"]);
    expect(screen.getAllByTestId("folder-row")[0]).toHaveTextContent("1 file");
    expect(screen.getAllByTestId("folder-row")[0]).toHaveTextContent("2.0 KB");
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows.map((row) => row.dataset.testid)).toEqual(["folder-row", "folder-row", "file-row"]);
    expect(screen.getByTestId("files-summary")).toHaveTextContent("3 files, 5.0 KB");

    await user.click(screen.getByRole("button", { name: "Grid view" }));
    expect(names("folder-tile")).toEqual(["Work", "Photos"]);
    expect(screen.getAllByTestId("folder-tile")[0]).toHaveTextContent("1 file, 2.0 KB");
  });

  it("open at their own address, and the breadcrumbs and Back lead out", async () => {
    const user = open("/");
    await user.click(await screen.findByRole("link", { name: "Work" }));
    await title("Work");
    await user.click(await screen.findByRole("link", { name: "2026" }));
    await title("2026");
    expect(window.location.pathname).toBe("/folders/y26");
    expect(screen.getByTestId("file-row")).toHaveTextContent("plan.pdf");

    const crumbs = within(screen.getByRole("navigation", { name: "Breadcrumbs" }));
    expect(crumbs.getAllByRole("link").map((link) => link.textContent)).toEqual(["Files", "Work"]);
    await user.click(crumbs.getByRole("link", { name: "Work" }));
    await title("Work");

    window.history.back();
    await title("2026");
  });

  it("open straight from the address, as after a reload", async () => {
    open("/folders/y26");
    await title("2026");
    expect(screen.getByTestId("file-row")).toHaveTextContent("plan.pdf");
  });

  it("say so when there is no such folder, with a way to Files", async () => {
    const user = open("/folders/gone");
    await screen.findByRole("heading", { name: "This folder does not exist" });
    expect(screen.queryByTestId("new-folder")).not.toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "Go to Files" }));
    await title("Files");
  });

  it("leave room for a kind picked in the strip: all its files, from every folder", async () => {
    const user = open("/");
    await user.click(await screen.findByRole("button", { name: /^Images/ }));
    expect(screen.getByTestId("file-row")).toHaveTextContent("sea.png");
    expect(screen.queryByTestId("folder-row")).not.toBeInTheDocument();
  });
});

describe("New folder", () => {
  it("creates one inside the opened folder and closes", async () => {
    const user = open("/folders/work");
    await user.click(await screen.findByRole("button", { name: "New folder" }));
    await user.type(screen.getByLabelText("Name"), " 2027 {Enter}");

    await waitFor(() => {
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    });
    expect(names("folder-row")).toEqual(["2026", "2027"]);
    expect(folders.at(-1)).toMatchObject({ name: "2027", parent_id: "work" });
  });

  it("keeps the dialog open with the reason when the name is taken", async () => {
    const user = open("/");
    await user.click(await screen.findByRole("button", { name: "New folder" }));
    const dialog = within(screen.getByRole("dialog", { name: "New folder" }));
    await user.type(dialog.getByLabelText("Name"), "Work{Enter}");

    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "A folder with this name already exists here.",
    );
    expect(dialog.getByLabelText("Name")).toBeInvalid();

    await user.click(dialog.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

describe("upload into a folder", () => {
  it("goes to the folder that is open", async () => {
    const user = open("/folders/work");
    await title("Work");
    await user.upload(screen.getByTestId("upload-input"), new File(["x"], "a.txt"));
    await waitFor(() => {
      expect(uploadBody).toMatchObject({ name: "a.txt", parent_id: "work" });
    });
  });

  it("names the folder while a file is dragged over the page", async () => {
    open("/folders/work");
    await title("Work");
    fireEvent.dragEnter(document.body, { dataTransfer: { types: ["Files"], items: [] } });
    expect(await screen.findByText("Drop to add to Work")).toBeInTheDocument();
  });
});
