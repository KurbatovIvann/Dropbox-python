import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-131: what a person sees while the server takes its time.

const at = "2026-12-20T10:12:00Z";
const WORK = { id: "work", name: "Work", parent_id: null, created_at: at, file_count: 1, size: 1 };
const PLAN = { id: "plan", name: "plan.pdf", size: 1, content_type: null, created_at: at };

/** Requests to these paths wait until the test lets them go. */
let held: Map<string, { wait: Promise<void>; go: () => void }>;
function hold(path: string) {
  let go: () => void = () => undefined;
  const wait = new Promise<void>((resolve) => {
    go = resolve;
  });
  held.set(path, { wait, go });
  return go;
}

const answers: Record<string, object> = {
  "/me": { id: "u1", email: "ann@example.com" },
  "/files": { items: [PLAN] },
  "/folders/root": { breadcrumbs: [], folders: [WORK], files: [PLAN] },
  "/folders/work": { breadcrumbs: [{ id: "work", name: "Work" }], folders: [], files: [PLAN] },
};
const server = setupServer(
  http.get("*/api/v1/*", async ({ request }) => {
    const path = new URL(request.url).pathname.replace("/api/v1", "");
    await held.get(path)?.wait;
    return HttpResponse.json(answers[path]);
  }),
);
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterEach(() => {
  vi.useRealTimers();
});
afterAll(() => {
  server.close();
});

beforeEach(async () => {
  window.scrollTo = vi.fn();
  held = new Map();
  sessionStorage.clear();
  localStorage.clear();
  const auth = createMockAuthAdapter(sessionStorage);
  setAuthAdapter(auth);
  await auth.signIn("ann@example.com", "password-1");
});

function open(path: string) {
  window.history.pushState({}, "", path);
  render(<App />);
}

describe("while the server takes its time", () => {
  it("a folder opens at once, under the name its parent gave it", async () => {
    const go = hold("/folders/work");
    open("/");
    await userEvent.click(await screen.findByRole("link", { name: "Work" }));

    expect(await screen.findByRole("heading", { level: 1, name: "Work" })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: "Loading files" })).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "Breadcrumbs" })).toHaveTextContent("Files");

    go();
    expect(await screen.findByTestId("file-row")).toHaveTextContent("plan.pdf");
    expect(screen.queryByTestId("files-skeleton")).not.toBeInTheDocument();
  });

  it("a folder opened from its address does not make up a name", async () => {
    const go = hold("/folders/work");
    open("/folders/work");
    await screen.findByTestId("files-skeleton");
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("Folder");

    go();
    expect(await screen.findByRole("heading", { level: 1, name: "Work" })).toBeInTheDocument();
  });

  it("the files do not wait for the storage strip", async () => {
    const go = hold("/files");
    open("/");
    expect(await screen.findByTestId("file-row")).toHaveTextContent("plan.pdf");
    expect(screen.getByTestId("strip-skeleton")).toBeInTheDocument();

    go();
    await waitFor(() => {
      expect(screen.queryByTestId("strip-skeleton")).not.toBeInTheDocument();
    });
    expect(screen.getByRole("img", { name: /Documents/ })).toBeInTheDocument();
  });

  it("what is on the screen stays while it is asked for again, under a progress line", async () => {
    open("/");
    await screen.findByTestId("file-row");
    await waitFor(() => {
      expect(screen.queryByTestId("progress-line")).not.toBeInTheDocument();
    });
    const go = hold("/folders/root");
    // Later than the answers count as fresh.
    vi.useFakeTimers({ toFake: ["Date"], now: Date.now() + 60_000 });
    window.dispatchEvent(new Event("visibilitychange"));

    expect(await screen.findByTestId("progress-line")).toBeInTheDocument();
    expect(screen.getByTestId("file-row")).toBeInTheDocument();
    go();
    await waitFor(() => {
      expect(screen.queryByTestId("progress-line")).not.toBeInTheDocument();
    });
  });

  it("a long wait says that it is one", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    hold("/folders/root");
    open("/");
    const loading = await screen.findByTestId("files-skeleton");
    expect(within(loading).queryByText(/longer than usual/)).not.toBeInTheDocument();
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await within(loading).findByText(/longer than usual/)).toBeInTheDocument();
  });
});
