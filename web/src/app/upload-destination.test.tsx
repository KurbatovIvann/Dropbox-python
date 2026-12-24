import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-130: a person sees where files go, before and during an upload.

const STORAGE = "https://storage.example.test";
const CORS = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "PUT" };
const TRIPS = { id: "trips", name: "Trips" };
let sentTo: unknown[] = [];
let holdFolder: Promise<void> | undefined;

const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/trash", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/folders/:id", async ({ params }) => {
    if (params.id === "root") return HttpResponse.json({ breadcrumbs: [], folders: [], files: [] });
    await holdFolder;
    return HttpResponse.json({ breadcrumbs: [TRIPS], folders: [], files: [] });
  }),
  http.post("*/api/v1/uploads", async ({ request }) => {
    const body = (await request.json()) as { name: string; parent_id?: string };
    sentTo.push(body.parent_id);
    return HttpResponse.json(
      { file_id: body.name, upload_url: `${STORAGE}/${body.name}`, headers: {}, expires_at: "" },
      { status: 201 },
    );
  }),
  http.options(`${STORAGE}/*`, () => new HttpResponse(null, { status: 204, headers: CORS })),
  http.put(`${STORAGE}/*`, async ({ request }) => {
    if (request.url.includes("stuck")) await new Promise(() => undefined);
    return new HttpResponse(null, { headers: CORS });
  }),
  http.post("*/api/v1/uploads/:id/complete", ({ params }) =>
    HttpResponse.json({
      id: params.id,
      name: params.id,
      size: 1,
      content_type: null,
      created_at: "2026-12-20T10:12:00Z",
      parent_id: "trips",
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
  sentTo = [];
  holdFolder = undefined;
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

const heading = (name: string) => screen.findByRole("heading", { name });
const file = (name: string) => new File(["x"], name);
const dragged = { dataTransfer: { types: ["Files"], items: [] } };

describe("where an upload goes", () => {
  it("is named by an empty folder, which opens the same picker as the header", async () => {
    const user = open("/folders/trips");
    await heading("This folder is empty");

    const frame = within(screen.getByTestId("no-files"));
    expect(frame.getByText("Trips")).toBeInTheDocument();
    const pick = vi.spyOn(screen.getByTestId<HTMLInputElement>("upload-input"), "click");
    await user.click(frame.getByRole("button", { name: "Choose files" }));
    await user.click(within(screen.getByRole("main")).getByRole("button", { name: "Upload" }));
    expect(pick).toHaveBeenCalledTimes(2);
  });

  it("is on every line, and stays right after the person leaves the folder", async () => {
    const user = open("/folders/trips");
    await heading("This folder is empty");
    await user.upload(screen.getByTestId("upload-input"), [
      file("a.txt"),
      file("stuck.txt"),
      file("b.txt"),
    ]);
    await screen.findByRole("progressbar", { name: "Uploading stuck.txt" });
    await user.click(screen.getByRole("link", { name: "Trash" }));
    await heading("Trash");

    const [done, running, waiting] = screen.getAllByTestId("upload-entry");
    expect(done).toHaveTextContent("Uploaded to Trips");
    expect(running).toHaveTextContent("To Trips");
    expect(waiting).toHaveTextContent("Waiting to go to Trips");
    expect(sentTo).toEqual(["trips", "trips"]);

    await user.click(screen.getByRole("link", { name: "Trips" }));
    await heading("Trips");
    expect(window.location.pathname).toBe("/folders/trips");
  });

  it("is Files on a page that is not a folder, which has no upload button", async () => {
    open("/trash");
    await heading("Trash");

    expect(screen.queryByTestId("upload-button")).not.toBeInTheDocument();
    fireEvent.dragEnter(document.body, dragged);
    expect(screen.getByTestId("drop-area")).toHaveTextContent("Drop to add to Files");
  });

  it("is never called Files while the folder is still loading", async () => {
    let answer: () => void = () => undefined;
    holdFolder = new Promise((resolve) => {
      answer = resolve;
    });
    open("/folders/trips");
    await screen.findByTestId("files-skeleton");

    expect(screen.getByTestId("upload-button")).toBeEnabled();
    fireEvent.dragEnter(document.body, dragged);
    expect(screen.getByTestId("drop-area")).toHaveTextContent("Drop to add to this folder");
    answer();
    await waitFor(() => {
      expect(screen.getByTestId("drop-area")).toHaveTextContent("Drop to add to Trips");
    });
  });
});
