import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// QA acceptance tests for DRO-132 (ADR-010): pressing things while a slow server is still busy.

const at = "2026-12-20T10:12:00Z";
const file = (name: string) => ({
  id: name,
  name,
  size: 1,
  content_type: null,
  created_at: at,
  parent_id: null,
  path: [],
});
const TRIPS = {
  id: "trips",
  name: "Trips",
  parent_id: null,
  created_at: at,
  file_count: 0,
  size: 0,
};

let files: ReturnType<typeof file>[];
let sent: string[];
/** Changes wait here until a test answers them. */
let waiting: Map<string, (response: Response) => void>;
let listsAnswer: boolean;

const server = setupServer(
  http.get("*/api/v1/*", ({ request }) => {
    if (!listsAnswer) return new Promise<Response>(() => undefined);
    const path = new URL(request.url).pathname.replace("/api/v1", "");
    if (path === "/me") return HttpResponse.json({ id: "u1", email: "ann@example.com" });
    if (path === "/files") return HttpResponse.json({ items: files });
    if (path === "/search")
      return HttpResponse.json({ folders: [], items: files, total: files.length });
    const isRoot = path === "/folders/root";
    return HttpResponse.json({
      breadcrumbs: isRoot ? [] : [{ id: "trips", name: "Trips" }],
      folders: isRoot ? [TRIPS] : [],
      files: isRoot ? files : [],
    });
  }),
  http.all("*/api/v1/nodes/*", ({ request }) => {
    const path = new URL(request.url).pathname.replace("/api/v1/nodes/", "");
    sent.push(path);
    return new Promise<Response>((resolve) => {
      waiting.set(path, resolve);
    });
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
  files = [file("a.txt"), file("b.txt"), file("c.txt")];
  sent = [];
  waiting = new Map();
  listsAnswer = true;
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
  return userEvent.setup();
}
async function choose(user: ReturnType<typeof userEvent.setup>, name: string, action: string) {
  await user.click(await screen.findByRole("button", { name: `Actions for ${name}` }));
  await user.click(screen.getByTestId(action));
}
async function answer(path: string, response: Response) {
  await waitFor(() => {
    expect(waiting.has(path)).toBe(true);
  });
  waiting.get(path)?.(response);
}
const refused = () => HttpResponse.json({ detail: "Try later.", status: 503 }, { status: 503 });
const names = () => screen.queryAllByTestId("file-open").map((button) => button.textContent);

describe("on a slow server", () => {
  it("a file put in trash from the search is gone from Files too, before its list loads", async () => {
    const user = open("/");
    await screen.findAllByTestId("file-open");
    await user.type(screen.getByRole("searchbox"), "txt{Enter}");
    await screen.findByRole("heading", { level: 1, name: "Results" });
    await choose(user, "a.txt", "action-trash");
    files = files.slice(1);
    await answer("a.txt/trash", HttpResponse.json({}));
    await screen.findByText("“a.txt” is in trash.");
    await waitFor(() => {
      expect(names()).toEqual(["b.txt", "c.txt"]);
    });

    listsAnswer = false;
    await user.click(screen.getByRole("link", { name: "Files" }));
    await screen.findByRole("heading", { level: 1, name: "Files" });
    expect(names()).toEqual(["b.txt", "c.txt"]);
  });

  it("of two files on their way to trash only the refused one comes back", async () => {
    const user = open("/");
    await choose(user, "a.txt", "action-trash");
    await choose(user, "b.txt", "action-trash");
    await waitFor(() => {
      expect(names()).toEqual(["c.txt"]);
    });

    files = [file("a.txt"), file("c.txt")];
    await answer("b.txt/trash", HttpResponse.json({}));
    await answer("a.txt/trash", refused());

    await waitFor(() => {
      expect(names()).toEqual(["a.txt", "c.txt"]);
    });
    expect(sent).toEqual(["a.txt/trash", "b.txt/trash"]);
  });

  it("a move cannot be changed or sent again while it runs, and a refusal gives it back", async () => {
    const user = open("/");
    await choose(user, "a.txt", "action-move");
    const dialog = within(await screen.findByRole("dialog"));
    const trips = await dialog.findByRole("radio", { name: "Trips" });
    await user.click(trips);
    const save = dialog.getByTestId("move-save");
    await user.dblClick(save);

    await waitFor(() => {
      expect(save).toHaveAttribute("aria-busy", "true");
    });
    expect(trips).toBeDisabled();
    expect(sent).toEqual(["a.txt"]);

    await answer("a.txt", refused());
    expect(await dialog.findByRole("alert")).toHaveTextContent("Try later.");
    expect(trips).toBeEnabled();
    expect(trips).toBeChecked();
    expect(save).toBeEnabled();
  });
});
