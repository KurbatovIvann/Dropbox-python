import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// Acceptance tests for DRO-130, written by the reviewer from "Done when" (ADR-010).

const STORAGE = "https://storage.example.test";
const CORS = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "PUT" };
const FOLDERS: Record<string, string> = { trips: "Trips", bills: "Bills" };
let sent: { name: string; parent: string | null }[] = [];

const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/links", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/trash", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/folders/:id", ({ params }) => {
    const id = String(params.id);
    if (id === "root") return HttpResponse.json({ breadcrumbs: [], folders: [], files: [] });
    const name = FOLDERS[id];
    if (!name) return HttpResponse.json({ title: "Not found", status: 404 }, { status: 404 });
    return HttpResponse.json({ breadcrumbs: [{ id, name }], folders: [], files: [] });
  }),
  http.post("*/api/v1/uploads", async ({ request }) => {
    const body = (await request.json()) as { name: string; parent_id?: string | null };
    sent.push({ name: body.name, parent: body.parent_id ?? null });
    return HttpResponse.json(
      { file_id: body.name, upload_url: `${STORAGE}/${body.name}`, headers: {}, expires_at: "" },
      { status: 201 },
    );
  }),
  http.options(`${STORAGE}/*`, () => new HttpResponse(null, { status: 204, headers: CORS })),
  http.put(`${STORAGE}/*`, () => new HttpResponse(null, { headers: CORS })),
  http.post("*/api/v1/uploads/:id/complete", ({ params }) =>
    HttpResponse.json({
      id: params.id,
      name: params.id,
      size: 1,
      content_type: null,
      created_at: "2026-12-20T10:12:00Z",
      parent_id: sent.find((one) => one.name === params.id)?.parent ?? null,
    }),
  ),
);

beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterEach(() => {
  server.resetHandlers();
});
afterAll(() => {
  server.close();
});
beforeEach(async () => {
  window.scrollTo = vi.fn();
  sent = [];
  sessionStorage.clear();
  localStorage.clear();
  const auth = createMockAuthAdapter(sessionStorage);
  setAuthAdapter(auth);
  await auth.signIn("ann@example.com", "password-1");
});

function open(path: string) {
  window.history.pushState({}, "", path);
  render(<App />);
  return userEvent.setup();
}

const drag = (name?: string) => ({
  dataTransfer: {
    types: ["Files"],
    items: name
      ? [
          {
            kind: "file",
            webkitGetAsEntry: () => ({ isDirectory: false, name }),
            getAsFile: () => new File(["x"], name),
          },
        ]
      : [],
  },
});

describe("DRO-130: upload with a visible destination", () => {
  it.each([
    ["/", "Files"],
    ["/folders/trips", "Trips"],
  ])("%s has Upload beside New folder in the page, none in the sidebar", async (path, name) => {
    open(path);
    await screen.findByRole("heading", { name, level: 1 });
    await screen.findByTestId("no-files");

    const upload = screen.getAllByTestId("upload-button");
    expect(upload).toHaveLength(1);
    const main = within(screen.getByRole("main"));
    expect(main.getByTestId("upload-button")).toBeVisible();
    expect(main.getByRole("button", { name: "New folder" })).toBeVisible();
    expect(screen.getByTestId("no-files")).toHaveTextContent(name);
  });

  it.each(["/recent", "/links", "/trash"])("%s sends dropped files to Files", async (path) => {
    open(path);
    await screen.findByRole("heading", { level: 1 });
    expect(screen.queryByTestId("upload-button")).not.toBeInTheDocument();

    fireEvent.dragEnter(document.body, drag());
    expect(screen.getByTestId("drop-area")).toHaveTextContent("Files");
    fireEvent.drop(document.body, drag("dropped.txt"));

    await waitFor(() => {
      expect(sent).toEqual([{ name: "dropped.txt", parent: null }]);
    });
    const line = within(await screen.findByTestId("upload-entry"));
    expect(await line.findByRole("link", { name: "Files" })).toHaveAttribute("href", "/");
  });

  it("keeps the folder of each file when they are picked in different folders", async () => {
    const user = open("/folders/trips");
    await screen.findByTestId("no-files");
    await user.upload(screen.getByTestId("upload-input"), new File(["x"], "ticket.txt"));
    const trips = await screen.findByRole("link", { name: "Trips" });
    expect(trips).toHaveAttribute("href", "/folders/trips");

    window.history.pushState({}, "", "/folders/bills");
    fireEvent.popState(window);
    await screen.findByRole("heading", { name: "Bills", level: 1 });
    await screen.findByTestId("no-files");
    await user.upload(screen.getByTestId("upload-input"), new File(["x"], "invoice.txt"));

    const bills = await screen.findByRole("link", { name: "Bills" });
    expect(bills).toHaveAttribute("href", "/folders/bills");
    expect(sent).toEqual([
      { name: "ticket.txt", parent: "trips" },
      { name: "invoice.txt", parent: "bills" },
    ]);
  });

  it("offers no upload into a folder that does not exist", async () => {
    open("/folders/gone");
    await waitFor(() => {
      expect(screen.queryByTestId("files-skeleton")).not.toBeInTheDocument();
    });
    await screen.findByRole("heading", { level: 1 });
    await waitFor(() => {
      expect(screen.queryByTestId("upload-button")).not.toBeInTheDocument();
    });
  });
});
