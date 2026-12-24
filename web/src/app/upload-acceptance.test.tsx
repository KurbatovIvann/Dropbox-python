import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";

import { apiAnswer, fakeFile, fakeServer, getFiles, getMe, problem } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// QA acceptance tests for DRO-99 (ADR-010): dropping, following and cancelling uploads.

const STORAGE = "https://storage.example.test";
const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "PUT",
  "Access-Control-Allow-Headers": "*",
};

let completed: string[] = [];
const server = fakeServer();
startSignedIn();

/** Storage never answers for "stuck.*"; the API refuses "refused.*". */
function serve() {
  completed = [];
  server.use(
    getMe(),
    ...getFiles(() => []),
    http.post("*/api/v1/uploads", async ({ request }) => {
      const { name } = (await request.json()) as { name: string };
      if (name.startsWith("refused")) return problem(409, "Not enough space left.");
      return apiAnswer(
        "UploadTicketOut",
        {
          file_id: name,
          upload_url: `${STORAGE}/${name}`,
          headers: {},
          expires_at: "2030-01-01T00:00:00Z",
        },
        201,
      );
    }),
    http.options(`${STORAGE}/*`, () => new HttpResponse(null, { status: 204, headers: CORS })),
    http.put(`${STORAGE}/*`, async ({ request }) => {
      if (request.url.includes("stuck")) await new Promise(() => undefined);
      return new HttpResponse(null, { status: 200, headers: CORS });
    }),
    http.post("*/api/v1/uploads/:id/complete", ({ params }) => {
      const name = String(params.id);
      completed.push(name);
      return apiAnswer("FileOut", fakeFile(name, { size: 1, created_at: "2026-12-20T10:12:00Z" }));
    }),
  );
}

const file = (name: string) => new File(["x"], name);

function drag(...files: File[]) {
  return {
    dataTransfer: {
      types: ["Files"],
      items: files.map((each) => ({
        kind: "file",
        getAsFile: () => each,
        webkitGetAsEntry: () => ({ isDirectory: false, name: each.name }),
      })),
    },
  };
}

function line(name: string) {
  const found = screen
    .getAllByTestId("upload-entry")
    .find((entry) => entry.textContent.includes(name));
  if (!found) throw new Error(`no line for ${name}`);
  return found;
}

describe("uploading", () => {
  beforeEach(async () => {
    serve();
    openApp();
    await screen.findByRole("heading", { name: "No files yet" });
  });

  it("starts every dropped file; a refused one shows why and the rest still arrive", async () => {
    const files = drag(file("one.txt"), file("refused.zip"), file("two.txt"));
    fireEvent.dragEnter(screen.getByRole("main"), files);
    expect(screen.getByTestId("drop-area")).toBeInTheDocument();
    fireEvent.drop(screen.getByRole("main"), files);
    expect(screen.queryByTestId("drop-area")).not.toBeInTheDocument();

    await waitFor(() => {
      expect(completed).toEqual(["one.txt", "two.txt"]);
    });
    expect(within(line("refused.zip")).getByRole("alert")).toHaveTextContent(
      "Not enough space left.",
    );
    await waitFor(() => {
      expect(within(line("two.txt")).getByRole("status")).toHaveTextContent("Uploaded");
    });
  });

  it("cancels only the chosen upload", async () => {
    await userEvent.upload(screen.getByTestId("upload-input"), [
      file("stuck.mp4"),
      file("next.txt"),
    ]);
    await screen.findByRole("progressbar", { name: "Uploading stuck.mp4" });
    await userEvent.click(screen.getByRole("button", { name: "Cancel stuck.mp4" }));

    await waitFor(() => {
      expect(completed).toEqual(["next.txt"]);
    });
    expect(screen.queryByText("stuck.mp4")).not.toBeInTheDocument();
  });

  it("collapses the tray without stopping the uploads", async () => {
    await userEvent.upload(screen.getByTestId("upload-input"), [file("stuck.mp4")]);
    await userEvent.click(await screen.findByRole("button", { name: "Hide uploads" }));

    expect(screen.getByTestId("upload-status-list")).not.toBeVisible();
    expect(screen.getByRole("heading", { name: "Uploading 1 file" })).toBeVisible();
  });

  it("hides the drop area when the files leave, even if the page changed under them", () => {
    const main = screen.getByRole("main");
    // An element the page takes away mid-drag (the skeleton, a finished upload's line). The
    // browser cannot tell the window that the files left it, because it is no longer in the page.
    const gone = main.appendChild(document.createElement("div"));
    fireEvent.dragEnter(gone, drag(file("a.txt")));
    gone.remove();
    fireEvent.dragEnter(main, drag(file("a.txt")));
    fireEvent.dragLeave(gone, drag(file("a.txt")));
    expect(screen.getByTestId("drop-area")).toBeInTheDocument();

    fireEvent.dragLeave(main, drag(file("a.txt")));
    expect(screen.queryByTestId("drop-area")).not.toBeInTheDocument();
  });
});
