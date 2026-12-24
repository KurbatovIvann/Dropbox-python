import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// QA acceptance tests for DRO-131 (ADR-010): a slow server, and one that answers badly in the end.

const at = "2026-12-20T10:12:00Z";
const WORK = { id: "work", name: "Work", parent_id: null, created_at: at, file_count: 0, size: 0 };

/** The answer of a path; a path that is not here never answers. */
let answers: Record<string, () => Response>;
const server = setupServer(
  http.get("*/api/v1/*", async ({ request }) => {
    const path = new URL(request.url).pathname.replace("/api/v1", "");
    return answers[path]?.() ?? new Promise<Response>(() => undefined);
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
  localStorage.clear();
  sessionStorage.clear();
  answers = {
    "/me": () => HttpResponse.json({ id: "u1", email: "ann@example.com" }),
    "/files": () => HttpResponse.json({ items: [] }),
    "/folders/root": () => HttpResponse.json({ breadcrumbs: [], folders: [WORK], files: [] }),
  };
  const adapter = createMockAuthAdapter(sessionStorage);
  await adapter.signIn("ann@example.com", "any-password");
  setAuthAdapter(adapter);
});
afterEach(() => {
  window.history.pushState({}, "", "/");
});

function open(path: string) {
  window.history.pushState({}, "", path);
  render(<App />);
}

describe("while the server takes its time", () => {
  it.each([
    ["Recent", "Loading files"],
    ["Shared links", "Loading links"],
    ["Trash", "Loading trash"],
  ])("%s shows its title and what it is waiting for", async (name, label) => {
    delete answers["/files"];
    open("/");
    await userEvent.click(await screen.findByRole("link", { name }));

    expect(await screen.findByRole("heading", { level: 1, name })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: label })).toBeInTheDocument();
  });

  it("the actions of a folder that still loads are there already", async () => {
    open("/");
    await userEvent.click(await screen.findByRole("link", { name: "Work" }));
    await screen.findByRole("heading", { level: 1, name: "Work" });

    expect(screen.getByRole("button", { name: "New folder" })).toBeEnabled();
    expect(screen.getByTestId("upload-button")).toHaveAttribute("title", "Upload to Work");
  });

  it("a folder that is gone says so, instead of loading for ever", async () => {
    answers["/folders/work"] = () =>
      HttpResponse.json({ title: "Not found", status: 404 }, { status: 404 });
    open("/");
    await userEvent.click(await screen.findByRole("link", { name: "Work" }));

    await waitFor(() => {
      expect(screen.queryByTestId("files-skeleton")).not.toBeInTheDocument();
    });
    expect(within(screen.getByRole("main")).getByRole("heading", { level: 2 })).toBeVisible();
  });

  it("search waits like every other page: nothing flashes when the answer is fast", async () => {
    open("/search?q=plan");

    expect(await screen.findByTestId("search-skeleton")).toHaveClass("animate-appear");
  });
});
