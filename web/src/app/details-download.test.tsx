import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { FileItem, FolderItem } from "@/lib/api";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-104: the details and the download of a file from its menu, through the whole app.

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
let asked: string[] = [];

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
    const opened = folders.find((item) => item.id === id);
    return HttpResponse.json({
      breadcrumbs: opened ? [{ id: opened.id, name: opened.name }] : [],
      folders: folders.filter((item) => item.parent_id === id),
      files: files.filter((item) => item.parent_id === id),
    });
  }),
  http.get("*/api/v1/files/:id/download", ({ params }) => {
    asked.push(String(params.id));
    return refuse("The file is not ready.");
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
  folders = [folder("work", "Work")];
  files = [PLAN, { ...PLAN, id: "deed", name: "deed.docx", parent_id: "work" }];
  asked = [];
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

describe("details", () => {
  it("say what the file is and where it is, and give the focus back", async () => {
    // Recent lists files from every folder, so the folder has to be asked for.
    const user = await openMenu("deed.docx", "/recent");
    await user.click(screen.getByRole("button", { name: "Details" }));
    const panel = screen.getByRole("dialog", { name: "Details of deed.docx" });
    expect(panel).toHaveTextContent("KindDocument");
    expect(panel).toHaveTextContent("Size1.0 KB");
    expect(await within(panel).findByText("Work")).toBeInTheDocument();
    await user.click(within(panel).getByRole("button", { name: "Close" }));
    expect(screen.getByRole("button", { name: "Actions for deed.docx" })).toHaveFocus();
  });

  it("of a folder count its files and offer no download", async () => {
    const user = await openMenu("Work");
    expect(screen.queryByRole("button", { name: "Download" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Details" }));
    const panel = screen.getByRole("dialog", { name: "Details of Work" });
    expect(panel).toHaveTextContent("KindFolder");
    expect(panel).toHaveTextContent("Contains0 files");
    expect(panel).toHaveTextContent("FolderFiles");
    expect(within(panel).queryByRole("button", { name: "Download" })).not.toBeInTheDocument();
  });
});

describe("download", () => {
  it.each(["menu", "details"])("from the %s says why it failed", async (from) => {
    const user = await openMenu(PLAN.name);
    if (from === "details") await user.click(screen.getByRole("button", { name: "Details" }));
    await user.click(screen.getByRole("button", { name: "Download" }));
    expect(await screen.findByTestId("notice")).toHaveTextContent(
      `Could not download “${PLAN.name}”. The file is not ready.`,
    );
    expect(asked).toEqual(["plan"]);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});
