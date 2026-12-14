import { render, screen, waitFor, within } from "@testing-library/react";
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
};

function problem(status: number, title: string, detail: string) {
  return HttpResponse.json(
    { type: "about:blank", title, status, detail },
    { status, headers: { "Content-Type": "application/problem+json" } },
  );
}

interface Calls {
  start: unknown[];
  put: { type: string | null; size: number; auth: string | null }[];
  complete: string[];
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
  const calls: Calls = { start: [], put: [], complete: [] };
  server.use(
    http.get("*/api/v1/files", () => HttpResponse.json({ items: [...files] })),
    http.post("*/api/v1/uploads", async ({ request }) => {
      const body = await request.json();
      calls.start.push(body);
      if (answers.start) return answers.start();
      return HttpResponse.json(
        {
          file_id: "f2",
          upload_url: `${STORAGE}/users/u1/f2?X-Amz-Signature=sig`,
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
    http.post("*/api/v1/uploads/:id/complete", ({ params }) => {
      calls.complete.push(String(params.id));
      if (answers.complete) return answers.complete();
      const file: FileItem = {
        id: "f2",
        name: "hello.txt",
        size: 5,
        content_type: "text/plain",
        created_at: "2026-12-14T07:00:00Z",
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

function pick() {
  return new File(["hello"], "hello.txt", { type: "text/plain" });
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
    expect(calls.complete).toEqual(["f2"]);
    expect(screen.getByTestId("upload-entry")).toHaveAttribute("data-status", "done");
    expect(screen.getByTestId("upload-button")).toBeEnabled();
  });

  it("shows a progress bar and allows one upload at a time while the PUT runs", async () => {
    let release: () => void = () => undefined;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    serveUploads({
      put: () => new HttpResponse(null, { status: 200, headers: CORS }),
      hold: held,
    });
    const user = await openHome();

    await user.upload(screen.getByTestId("upload-input"), pick());

    const bar = await screen.findByRole("progressbar", { name: "Uploading hello.txt" });
    expect(bar).toHaveAttribute("aria-valuemin", "0");
    expect(bar).toHaveAttribute("aria-valuemax", "100");
    expect(screen.getByTestId("upload-button")).toBeDisabled();
    expect(screen.getByTestId("upload-button")).toHaveTextContent("Uploading");

    release();
    await waitFor(() => {
      expect(screen.getAllByTestId("file-row")).toHaveLength(2);
    });
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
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
