import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";

import { apiFetch, type FileItem } from "@/lib/api";
import { apiAnswer, fakeFile, fakeServer, getFiles, getMe } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// DRO-110: how much space is taken, and the limits on uploads, through the whole app.

const MB = 1024 * 1024;
const FILM: FileItem = fakeFile("film.mp4", {
  id: "film",
  size: 100 * MB,
  content_type: "video/mp4",
  created_at: "2026-12-11T08:30:00Z",
});
const HOURLY = "You can start 60 uploads an hour. Try again a little later.";

let started: string[] = [];
const server = fakeServer(
  getMe({ used_bytes: 130 * MB, reserved_bytes: 20 * MB }),
  ...getFiles(() => [FILM]),
  http.get("*/api/v1/folders/work", () =>
    apiAnswer("FolderContentsOut", {
      breadcrumbs: [{ id: "work", name: "Work" }],
      folders: [],
      files: [FILM],
    }),
  ),
  http.post("*/api/v1/uploads", async ({ request }) => {
    started.push(((await request.json()) as FileItem).name);
    return HttpResponse.json(
      { title: "Too Many Requests", status: 429, detail: HOURLY },
      {
        status: 429,
        headers: { "Content-Type": "application/problem+json", "Retry-After": "1200" },
      },
    );
  }),
);
startSignedIn();

beforeEach(() => {
  started = [];
});

describe("space", () => {
  it("is shown at the top level: taken, in trash and free", async () => {
    openApp("/");
    await waitFor(() => {
      expect(screen.getByTestId("files-summary")).toHaveTextContent("1 file, 130 MB of 250 MB");
    });
    expect(
      screen.getByRole("img", {
        name: "Space by kind: Video 100 MB, Trash 30 MB, Free 100 MB",
      }),
    ).toBeInTheDocument();
  });

  it("is not mixed up with the size of one folder", async () => {
    openApp("/folders/work");
    expect(await screen.findByTestId("files-summary")).toHaveTextContent(/^1 file, 100 MB$/);
  });

  it("is forgotten with the files when the server ends the session", async () => {
    openApp("/");
    await screen.findByTestId("file-row");
    server.use(http.get("*/api/v1/me", () => new HttpResponse(null, { status: 401 })));
    await act(() => apiFetch("/me"));
    await waitFor(() => {
      expect(window.location.pathname).toBe("/sign-in");
    });

    // The next account gets no answers yet, so whatever shows is left over.
    server.use(http.get("*/api/v1/folders/root", () => new Promise<never>(() => undefined)));
    server.use(getMe({ id: "u2", email: "bob@example.com" }));
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText(/email/i), "bob@example.com");
    await user.type(screen.getByLabelText(/password/i, { selector: "input" }), "password-1");
    await user.click(screen.getByRole("button", { name: /^sign in$/i }));
    expect(await screen.findByTestId("files-skeleton")).toBeInTheDocument();
    expect(screen.queryByText(FILM.name)).not.toBeInTheDocument();
  });
});

describe("too many uploads", () => {
  it("fail together with the reason, without asking the server about each", async () => {
    const user = openApp("/");
    await screen.findByTestId("file-row");
    await user.upload(
      screen.getByTestId("upload-input"),
      ["a.txt", "b.txt", "c.txt"].map((name) => new File(["x"], name)),
    );
    await waitFor(() => {
      expect(screen.getAllByText(HOURLY)).toHaveLength(3);
    });
    expect(started).toEqual(["a.txt"]);
  });
});
