import { createEvent, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { FileItem } from "@/lib/api";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-28: the `/` route wires the files list and the upload flow together.

const server = setupServer();
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterEach(() => {
  server.resetHandlers();
});
afterAll(() => {
  server.close();
});

const STORAGE = "https://storage.example.com/dbx-test";
// Like the bucket CORS rule (DRO-30): any origin may PUT with a Content-Type header.
const CORS = { "Access-Control-Allow-Origin": "*" };
const EXISTING: FileItem = {
  id: "f1",
  name: "notes.txt",
  size: 1024,
  content_type: "text/plain",
  created_at: "2026-12-10T08:30:00Z",
  parent_id: null,
};

function problem(status: number, title: string, detail: string) {
  return HttpResponse.json(
    { type: "about:blank", title, status, detail },
    { status, headers: { "Content-Type": "application/problem+json" } },
  );
}

interface Calls {
  start: { name: string; size: number; content_type: string }[];
  put: { type: string | null; size: number; auth: string | null }[];
  complete: string[];
  cancel: string[];
}

/** A fake API and storage. `answers` overrides one step with an error response. */
function serveUploads(
  answers: {
    start?: () => Response;
    put?: () => Response;
    complete?: () => Response;
    /** The PUT answers only after this settles. */
    hold?: Promise<void>;
  } = {},
) {
  const files: FileItem[] = [EXISTING];
  const calls: Calls = { start: [], put: [], complete: [], cancel: [] };
  server.use(
    http.get("*/api/v1/files", () => HttpResponse.json({ items: [...files] })),
    http.get("*/api/v1/folders/root", () =>
      HttpResponse.json({ breadcrumbs: [], folders: [], files: [...files] }),
    ),
    http.post("*/api/v1/uploads", async ({ request }) => {
      const body = (await request.json()) as Calls["start"][number];
      calls.start.push(body);
      if (answers.start) return answers.start();
      return HttpResponse.json(
        {
          file_id: `new-${body.name}`,
          upload_url: `${STORAGE}/users/u1/${body.name}?X-Amz-Signature=sig`,
          headers: { "Content-Type": "text/plain" },
          expires_at: "2026-12-14T09:00:00Z",
        },
        { status: 201 },
      );
    }),
    http.options(
      `${STORAGE}/*`,
      () =>
        new HttpResponse(null, {
          status: 204,
          headers: {
            ...CORS,
            "Access-Control-Allow-Methods": "PUT",
            "Access-Control-Allow-Headers": "content-type",
          },
        }),
    ),
    http.put(`${STORAGE}/*`, async ({ request }) => {
      calls.put.push({
        type: request.headers.get("Content-Type"),
        size: (await request.arrayBuffer()).byteLength,
        auth: request.headers.get("Authorization"),
      });
      await answers.hold;
      return answers.put ? answers.put() : new HttpResponse(null, { status: 200, headers: CORS });
    }),
    http.delete("*/api/v1/uploads/:id", ({ params }) => {
      calls.cancel.push(String(params.id));
      return new HttpResponse(null, { status: 204 });
    }),
    http.post("*/api/v1/uploads/:id/complete", ({ params }) => {
      calls.complete.push(String(params.id));
      if (answers.complete) return answers.complete();
      const file: FileItem = {
        id: String(params.id),
        name: String(params.id).replace("new-", ""),
        size: 5,
        content_type: "text/plain",
        created_at: "2026-12-14T07:00:00Z",
        parent_id: null,
      };
      files.unshift(file);
      return HttpResponse.json(file);
    }),
  );
  return calls;
}

async function openHome() {
  window.history.pushState({}, "", "/");
  render(<App />);
  const user = userEvent.setup();
  await screen.findByTestId("files-table");
  return user;
}

function pick(name = "hello.txt") {
  return new File(["hello"], name, { type: "text/plain" });
}

/** A PUT that does not answer until `release` is called. */
function holdPut() {
  let release: () => void = () => undefined;
  const hold = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { hold, release };
}

/** What a browser hands over for dragged files; a folder only shows in its entry. */
function dragged(files: File[], folders: string[] = []) {
  return {
    types: ["Files"],
    items: [
      ...files.map((file) => ({
        kind: "file",
        getAsFile: () => file,
        webkitGetAsEntry: () => ({ isDirectory: false, name: file.name }),
      })),
      ...folders.map((name) => ({
        kind: "file",
        getAsFile: () => new File([], name),
        webkitGetAsEntry: () => ({ isDirectory: true, name }),
      })),
    ],
  };
}

describe("upload from /", () => {
  beforeEach(() => {
    window.scrollTo = vi.fn();
    sessionStorage.clear();
    sessionStorage.setItem("dbx-auth-mock-session", "ann@example.com");
    setAuthAdapter(createMockAuthAdapter(sessionStorage));
  });

  it("presigns, PUTs to storage, completes, and shows the file without a reload", async () => {
    const calls = serveUploads();
    const user = await openHome();

    await user.upload(screen.getByTestId("upload-input"), pick());

    const rows = await waitFor(() => {
      const found = screen.getAllByTestId("file-row");
      expect(found).toHaveLength(2);
      return found;
    });
    expect(rows[0]).toHaveTextContent("hello.txt");
    expect(calls.start).toEqual([{ name: "hello.txt", size: 5, content_type: "text/plain" }]);
    expect(calls.put).toEqual([{ type: "text/plain", size: 5, auth: null }]);
    expect(calls.complete).toEqual(["new-hello.txt"]);
    expect(screen.getByTestId("upload-entry")).toHaveAttribute("data-status", "done");
    expect(screen.getByTestId("upload-button")).toBeEnabled();
  });

  it("sends several files one after another and shows each one's state", async () => {
    const { hold, release } = holdPut();
    const calls = serveUploads({ hold });
    const user = await openHome();

    await user.upload(screen.getByTestId("upload-input"), [pick("a.txt"), pick("b.txt")]);

    const bar = await screen.findByRole("progressbar", { name: "Uploading a.txt" });
    expect(bar).toHaveAttribute("aria-valuemin", "0");
    expect(bar).toHaveAttribute("aria-valuemax", "100");
    expect(screen.getByRole("heading", { name: "Uploading 2 files" })).toBeInTheDocument();
    expect(screen.getAllByTestId("upload-entry")[1]).toHaveAttribute("data-status", "waiting");
    expect(calls.start.map((body) => body.name)).toEqual(["a.txt"]);
    expect(screen.getByTestId("upload-button")).toBeEnabled();

    await user.click(screen.getByRole("button", { name: "Hide uploads" }));
    expect(screen.getByTestId("upload-status-list")).not.toBeVisible();
    await user.click(screen.getByRole("button", { name: "Show uploads" }));
    expect(screen.getByTestId("upload-status-list")).toBeVisible();

    release();
    expect(await screen.findByRole("heading", { name: "Uploads finished" })).toBeInTheDocument();
    expect(screen.getAllByTestId("file-row")).toHaveLength(3);
    expect(calls.complete).toEqual(["new-a.txt", "new-b.txt"]);

    await user.click(screen.getByRole("button", { name: "Close uploads" }));
    expect(screen.queryByRole("region", { name: "Uploads" })).not.toBeInTheDocument();
  });

  it("cancels the running upload and goes on with the next one", async () => {
    const { hold, release } = holdPut();
    const calls = serveUploads({ hold });
    const user = await openHome();
    await user.upload(screen.getByTestId("upload-input"), [pick("a.txt"), pick("b.txt")]);
    await waitFor(() => {
      expect(calls.put).toHaveLength(1);
    });

    await user.click(screen.getByRole("button", { name: "Cancel a.txt" }));
    expect(await screen.findByRole("progressbar", { name: "Uploading b.txt" })).toBeVisible();
    release();

    expect(await screen.findByRole("heading", { name: "Uploads finished" })).toBeInTheDocument();
    expect(calls.complete).toEqual(["new-b.txt"]);
    expect(calls.cancel).toEqual(["new-a.txt"]);
    expect(screen.queryByText("a.txt")).not.toBeInTheDocument();
  });

  it("gives the reservation back after a failed PUT", async () => {
    const calls = serveUploads({
      put: () => new HttpResponse(null, { status: 403, headers: CORS }),
    });
    const user = await openHome();

    await user.upload(screen.getByTestId("upload-input"), pick());

    await screen.findByRole("alert");
    await waitFor(() => {
      expect(calls.cancel).toEqual(["new-hello.txt"]);
    });
    expect(calls.complete).toEqual([]);
  });

  it("never starts a waiting file that was cancelled", async () => {
    const { hold, release } = holdPut();
    const calls = serveUploads({ hold });
    const user = await openHome();
    await user.upload(screen.getByTestId("upload-input"), [pick("a.txt"), pick("b.txt")]);

    await user.click(screen.getByRole("button", { name: "Cancel b.txt" }));
    release();

    expect(await screen.findByRole("heading", { name: "Uploads finished" })).toBeInTheDocument();
    expect(calls.start.map((body) => body.name)).toEqual(["a.txt"]);
  });

  it("stops on sign-out", async () => {
    const { hold, release } = holdPut();
    const calls = serveUploads({ hold });
    const user = await openHome();
    await user.upload(screen.getByTestId("upload-input"), [pick("a.txt"), pick("b.txt")]);
    await waitFor(() => {
      expect(calls.put).toHaveLength(1);
    });

    await user.click(screen.getByTestId("sign-out-button"));
    await screen.findByRole("heading", { name: "Sign in" });
    release();
    await new Promise((resolve) => setTimeout(resolve, 50));

    expect(calls.start).toHaveLength(1);
    expect(calls.complete).toEqual([]);
  });

  it("uploads files dropped anywhere and explains that a folder cannot be", async () => {
    const calls = serveUploads();
    await openHome();
    const dataTransfer = dragged([pick("a.txt")], ["Holiday"]);

    fireEvent.dragEnter(document.body, { dataTransfer });
    expect(screen.getByTestId("drop-area")).toHaveTextContent("Drop to add to Files");
    fireEvent.drop(document.body, { dataTransfer });

    expect(screen.queryByTestId("drop-area")).not.toBeInTheDocument();
    expect(await screen.findByRole("alert")).toHaveTextContent("Folders cannot be uploaded");
    await waitFor(() => {
      expect(screen.getAllByTestId("file-row")).toHaveLength(2);
    });
    expect(calls.start.map((body) => body.name)).toEqual(["a.txt"]);
  });

  it("hides the drop hint when the files leave, and ignores dragged text", async () => {
    serveUploads();
    await openHome();
    const dataTransfer = dragged([pick()]);

    fireEvent.dragEnter(document.body, { dataTransfer });
    fireEvent.dragEnter(screen.getByTestId("files-table"), { dataTransfer });
    fireEvent.dragLeave(document.body, { dataTransfer });
    expect(screen.getByTestId("drop-area")).toBeInTheDocument();
    fireEvent.dragLeave(screen.getByTestId("files-table"), { dataTransfer });
    expect(screen.queryByTestId("drop-area")).not.toBeInTheDocument();

    const text = { dataTransfer: { types: ["text/plain"], items: [] } };
    fireEvent.dragEnter(document.body, text);
    expect(screen.queryByTestId("drop-area")).not.toBeInTheDocument();
    const drop = createEvent.drop(document.body, text);
    fireEvent(document.body, drop);
    expect(drop.defaultPrevented).toBe(false);
  });

  it.each([
    [
      "413 too large",
      { start: () => problem(413, "Content Too Large", "A file can be at most 104857600 bytes.") },
      /too large/,
    ],
    [
      "507 quota",
      { start: () => problem(507, "Insufficient Storage", "Your storage quota is full.") },
      /quota is full/,
    ],
    [
      "409 on complete",
      { complete: () => problem(409, "Conflict", "The size does not match. Start a new upload.") },
      /size does not match/,
    ],
    [
      "a failed PUT",
      { put: () => new HttpResponse(null, { status: 403, headers: CORS }) },
      /Storage rejected/,
    ],
  ])("shows a readable error for %s and keeps the list usable", async (_case, answers, text) => {
    serveUploads(answers);
    const user = await openHome();

    await user.upload(screen.getByTestId("upload-input"), pick());

    const entry = await screen.findByTestId("upload-entry");
    await waitFor(() => {
      expect(entry).toHaveAttribute("data-status", "failed");
    });
    expect(within(entry).getByRole("alert")).toHaveTextContent(text);
    expect(screen.getAllByTestId("file-row")).toHaveLength(1);
    expect(screen.getByTestId("upload-button")).toBeEnabled();

    await user.click(within(entry).getByRole("button", { name: /Dismiss/ }));
    expect(screen.queryByTestId("upload-entry")).not.toBeInTheDocument();
  });

  it("does not PUT or complete when the API refuses to presign", async () => {
    const calls = serveUploads({
      start: () => problem(507, "Insufficient Storage", "Your storage quota is full."),
    });
    const user = await openHome();

    await user.upload(screen.getByTestId("upload-input"), pick());

    await screen.findByRole("alert");
    expect(calls.put).toEqual([]);
    expect(calls.complete).toEqual([]);
  });
});
