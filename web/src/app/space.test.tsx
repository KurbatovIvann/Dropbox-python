import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { apiFetch, type FileItem } from "@/lib/api";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-110: how much space is taken, and the limits on uploads, through the whole app.

const MB = 1024 * 1024;
const FILM: FileItem = {
  id: "film",
  name: "film.mp4",
  size: 100 * MB,
  content_type: "video/mp4",
  created_at: "2026-12-11T08:30:00Z",
  parent_id: null,
};
const HOURLY = "You can start 60 uploads an hour. Try again a little later.";

let started: string[] = [];
const server = setupServer(
  http.get("*/api/v1/me", () =>
    HttpResponse.json({
      id: "u1",
      email: "ann@example.com",
      email_verified: true,
      quota_bytes: 250 * MB,
      used_bytes: 130 * MB,
      reserved_bytes: 20 * MB,
    }),
  ),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [FILM] })),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [], files: [FILM] }),
  ),
  http.get("*/api/v1/folders/work", () =>
    HttpResponse.json({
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
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterAll(() => {
  server.close();
});

beforeEach(async () => {
  window.scrollTo = vi.fn();
  started = [];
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

function open(path: string) {
  window.history.pushState({}, "", path);
  render(<App />);
  return userEvent.setup();
}

describe("space", () => {
  it("is shown at the top level: taken, in trash and free", async () => {
    open("/");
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
    open("/folders/work");
    expect(await screen.findByTestId("files-summary")).toHaveTextContent(/^1 file, 100 MB$/);
  });

  it("is forgotten with the files when the server ends the session", async () => {
    open("/");
    await screen.findByTestId("file-row");
    server.use(http.get("*/api/v1/me", () => new HttpResponse(null, { status: 401 })));
    await act(() => apiFetch("/me"));
    await waitFor(() => {
      expect(window.location.pathname).toBe("/sign-in");
    });

    // The next account gets no answers yet, so whatever shows is left over.
    server.use(http.get("*/api/v1/folders/root", () => new Promise<never>(() => undefined)));
    server.use(http.get("*/api/v1/me", () => HttpResponse.json({ id: "u2" })));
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
    const user = open("/");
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
