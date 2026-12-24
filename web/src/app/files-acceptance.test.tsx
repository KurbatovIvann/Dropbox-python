import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// QA acceptance tests for DRO-98 (ADR-010): the file list through the whole app.

const EMAIL = "ann@example.com";
const MB = 1024 * 1024;
const FILES = [
  ["ridge.jpg", 6 * MB],
  ["dawn.png", 2 * MB],
  ["Договір.pdf", 4 * MB],
  ["walk.mp4", 20 * MB],
].map(([name, size], index) => ({
  id: `f${String(index)}`,
  name,
  size,
  content_type: null,
  created_at: "2026-12-20T10:12:00Z",
}));

const server = setupServer();
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterEach(() => {
  server.resetHandlers();
  localStorage.clear();
});
afterAll(() => {
  server.close();
});

function open(items: unknown[] = FILES) {
  server.use(
    http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: EMAIL })),
    http.get("*/api/v1/files", () => HttpResponse.json({ items })),
    http.get("*/api/v1/folders/root", () =>
      HttpResponse.json({ breadcrumbs: [], folders: [], files: items }),
    ),
  );
  setAuthAdapter(createMockAuthAdapter(sessionStorage));
  render(<App />);
}

describe("file list", () => {
  beforeEach(async () => {
    window.scrollTo = vi.fn();
    localStorage.clear();
    sessionStorage.clear();
    await createMockAuthAdapter(sessionStorage).signIn(EMAIL, "any-password");
    window.history.pushState({}, "", "/");
  });

  it("shows count, total, a strip with one slice per file, and rows with size and date", async () => {
    open();

    expect(await screen.findByTestId("files-summary")).toHaveTextContent("4 files, 32 MB");
    const strip = await screen.findByRole("img", {
      name: /Images 8\.0 MB.*Documents 4\.0 MB.*Video 20 MB/,
    });
    expect(strip.querySelectorAll("[class*=bg-kind-]")).toHaveLength(4);
    const row = screen.getAllByTestId("file-row")[2];
    expect(row).toHaveTextContent("Договір.pdf");
    expect(row).toHaveTextContent("4.0 MB");
    expect(row).toHaveTextContent("2026");
    expect(row?.querySelector("svg")).toBeInTheDocument();
  });

  it("filters by kind in both views, and the filter survives switching the view", async () => {
    open();
    const legend = await screen.findByRole("group", { name: "Show only" });
    await userEvent.click(within(legend).getByRole("button", { name: /^Images/ }));
    expect(screen.getAllByTestId("file-row")).toHaveLength(2);

    await userEvent.click(screen.getByRole("button", { name: "Grid view" }));
    expect(screen.getAllByTestId("file-tile")).toHaveLength(2);

    await userEvent.click(within(legend).getByRole("button", { name: /^Images/ }));
    expect(screen.getAllByTestId("file-tile")).toHaveLength(4);
  });

  it("remembers the tiles when the app is opened again", async () => {
    open();
    await userEvent.click(await screen.findByRole("button", { name: "Grid view" }));
    cleanup();
    open();

    expect(await screen.findAllByTestId("file-tile")).toHaveLength(4);
    expect(screen.queryByTestId("file-row")).not.toBeInTheDocument();
  });

  it("offers only the upload when there are no files", async () => {
    open([]);

    expect(await screen.findByRole("heading", { name: "No files yet" })).toBeInTheDocument();
    expect(screen.getByTestId("upload-button")).toBeInTheDocument();
    expect(screen.queryByTestId("view-grid")).not.toBeInTheDocument();
  });

  it("recovers from a failed load with Retry", async () => {
    open();
    let failing = true;
    server.use(
      http.get("*/api/v1/folders/root", () =>
        failing
          ? HttpResponse.json(
              { type: "about:blank", title: "Bad request", status: 400, detail: "Broken." },
              { status: 400, headers: { "Content-Type": "application/problem+json" } },
            )
          : HttpResponse.json({ breadcrumbs: [], folders: [], files: FILES }),
      ),
    );
    const alert = await screen.findByRole("alert", {}, { timeout: 15_000 });
    expect(alert).toHaveTextContent("Could not load your files. Broken.");

    failing = false;
    await userEvent.click(within(alert).getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(screen.getAllByTestId("file-row")).toHaveLength(4);
    });
  }, 20_000);
});
