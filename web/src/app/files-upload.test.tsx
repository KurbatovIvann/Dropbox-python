import { act, createEvent, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { http, HttpResponse } from "msw/http";
import { describe, expect, it, vi } from "vitest";

import type { FileItem } from "@/lib/api";
import { apiAnswer, fakeFile, fakeServer, getFiles, problem } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";
import { stubXhr } from "@/test/xhr";

// DRO-28: the `/` route wires the files list and the upload flow together.

const server = fakeServer();
startSignedIn();

const STORAGE = "https://storage.example.com/dbx-test";
// Like the bucket CORS rule (DRO-30): any origin may PUT with a Content-Type header.
const CORS = { "Access-Control-Allow-Origin": "*" };
const EXISTING: FileItem = fakeFile("notes.txt", { id: "f1", content_type: "text/plain" });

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
  existing: FileItem[] = [EXISTING],
) {
  const files = [...existing];
  const calls: Calls = { start: [], put: [], complete: [], cancel: [] };
  server.use(
    ...getFiles(() => [...files]),
    http.post("*/api/v1/uploads", async ({ request }) => {
      const body = (await request.json()) as Calls["start"][number];
      calls.start.push(body);
      if (answers.start) return answers.start();
      return apiAnswer(
        "UploadTicketOut",
        {
          file_id: `new-${body.name}`,
          upload_url: `${STORAGE}/users/u1/${body.name}?X-Amz-Signature=sig`,
          headers: { "Content-Type": "text/plain" },
          expires_at: "2026-12-14T09:00:00Z",
        },
        201,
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
      const file: FileItem = fakeFile(String(params.id).replace("new-", ""), {
        id: String(params.id),
        size: 5,
        content_type: "text/plain",
        created_at: "2026-12-14T07:00:00Z",
      });
      files.unshift(file);
      return apiAnswer("FileOut", file);
    }),
  );
  return calls;
}

async function openHome() {
  const user = openApp("/");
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

  it("is offered by an empty account, and fills its list without a reload", async () => {
    serveUploads({}, []);
    const user = openApp("/");
    await screen.findByRole("heading", { name: "No files yet" });
    expect(screen.queryByTestId("files-table")).not.toBeInTheDocument();
    const picker = screen.getByTestId("upload-input");
    const opened = vi.spyOn(picker, "click");
    await user.click(screen.getByTestId("upload-here"));
    expect(opened).toHaveBeenCalledOnce();

    await user.upload(picker, pick());

    expect(await screen.findByTestId("file-row")).toHaveTextContent("hello.txt");
    expect(screen.queryByRole("heading", { name: "No files yet" })).not.toBeInTheDocument();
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

  it("moves the progress bar while the bytes go out", async () => {
    const requests = stubXhr();
    serveUploads();
    const user = await openHome();
    await user.upload(screen.getByTestId("upload-input"), pick("a.txt"));
    const bar = await screen.findByRole("progressbar", { name: "Uploading a.txt" });
    await waitFor(() => {
      expect(requests).toHaveLength(1);
    });
    expect(bar).toHaveAttribute("aria-valuenow", "0");

    act(() => requests[0]?.progress(50, 200));
    expect(bar).toHaveAttribute("aria-valuenow", "25");
    act(() => requests[0]?.progress(150, 200));
    expect(bar).toHaveAttribute("aria-valuenow", "75");

    act(() => requests[0]?.answer(200));
    expect(await screen.findByRole("heading", { name: "Uploads finished" })).toBeInTheDocument();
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

  it("uploads another file after storage refused one, and shows both results", async () => {
    const refusals = [new HttpResponse(null, { status: 403, headers: CORS })];
    const calls = serveUploads({
      put: () => refusals.shift() ?? new HttpResponse(null, { status: 200, headers: CORS }),
    });
    const user = await openHome();
    await user.upload(screen.getByTestId("upload-input"), pick("refused.txt"));
    await screen.findByRole("heading", { name: "1 upload failed" });

    await user.upload(screen.getByTestId("upload-input"), pick("second.txt"));

    await waitFor(() => {
      expect(screen.getAllByTestId("file-row")).toHaveLength(2);
    });
    expect(screen.getAllByTestId("file-row")[0]).toHaveTextContent("second.txt");
    const [failed, done, ...others] = screen.getAllByTestId("upload-entry");
    expect(failed).toHaveTextContent("refused.txt");
    expect(failed).toHaveAttribute("data-status", "failed");
    expect(done).toHaveTextContent("second.txt");
    expect(done).toHaveAttribute("data-status", "done");
    expect(others).toEqual([]);
    expect(calls.complete).toEqual(["new-second.txt"]);
  });

  it("says that a network failure interrupted the upload, and leaves the list alone", async () => {
    const calls = serveUploads({ put: () => HttpResponse.error() });
    const user = await openHome();

    await user.upload(screen.getByTestId("upload-input"), pick());

    expect(await screen.findByRole("alert")).toHaveTextContent("The upload was interrupted");
    expect(screen.getByTestId("upload-entry")).toHaveAttribute("data-status", "failed");
    // Giving the reservation back is the last call of a failed upload.
    await waitFor(() => {
      expect(calls.cancel).toEqual(["new-hello.txt"]);
    });
    expect(calls.put).toHaveLength(1);
    expect(calls.complete).toEqual([]);
    expect(screen.getAllByTestId("file-row")).toHaveLength(1);
    expect(screen.getByTestId("file-row")).toHaveTextContent("notes.txt");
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
      { start: () => problem(413, "A file can be at most 104857600 bytes.") },
      /too large/,
    ],
    ["507 quota", { start: () => problem(507, "Your storage quota is full.") }, /quota is full/],
    [
      "409 on complete",
      { complete: () => problem(409, "The size does not match. Start a new upload.") },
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
      start: () => problem(507, "Your storage quota is full."),
    });
    const user = await openHome();

    await user.upload(screen.getByTestId("upload-input"), pick());

    await screen.findByRole("alert");
    expect(calls.put).toEqual([]);
    expect(calls.complete).toEqual([]);
  });
});
