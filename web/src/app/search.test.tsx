import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { FileItem } from "@/lib/api";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-105: search and Recent through the whole app, because the address holds the search.

const file = (name: string, created_at = "2026-12-10T08:30:00Z"): FileItem => ({
  id: name,
  name,
  size: 1024,
  content_type: null,
  created_at,
  parent_id: null,
});
const FOUND = [
  { ...file("laptop-receipt.pdf"), path: [{ id: "d1", name: "Contracts" }] },
  { ...file("Old Laptop.zip"), path: [] },
];

let files: FileItem[] = [];
let asked: string[] = [];
const results = (items: (typeof FOUND)[number][]) =>
  HttpResponse.json({ folders: [], items, total: items.length });
let answer: (q: string) => Response = () => results([]);

const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: files })),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [], files: files }),
  ),
  http.get("*/api/v1/search", ({ request }) => {
    const q = new URL(request.url).searchParams.get("q") ?? "";
    asked.push(q);
    return answer(q);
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
  files = [];
  asked = [];
  answer = () => results(FOUND);
  const adapter = createMockAuthAdapter(sessionStorage);
  await adapter.signIn("ann@example.com", "any-password");
  setAuthAdapter(adapter);
});
afterEach(() => {
  server.resetHandlers();
  window.history.pushState({}, "", "/");
});

async function open(path: string, heading: string) {
  window.history.pushState({}, "", path);
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: heading });
  return { user: userEvent.setup(), box: screen.getByRole("searchbox", { name: "Search files" }) };
}

const address = () => window.location.pathname + window.location.search;

describe("search", () => {
  it("asks once after typing stops and marks the matches, with their folders", async () => {
    const { user, box } = await open("/", "Files");
    await user.type(box, "laptop");

    const rows = await screen.findAllByTestId("file-row");
    expect(asked).toEqual(["laptop"]);
    expect(address()).toBe("/search?q=laptop");
    expect(rows[0]).toHaveTextContent("Contracts");
    expect(rows[1]).toHaveTextContent("In Files");
    expect(rows.map((row) => row.querySelector("mark")?.textContent)).toEqual(["laptop", "Laptop"]);
    expect(screen.getByTestId("search-note")).toHaveTextContent("2 matches for laptop");
    expect(box).toHaveFocus();
  });

  it("takes punctuation literally when it marks a match", async () => {
    answer = () => results([{ ...file("a(b).txt"), path: [] }]);
    await open("/search?q=(b", "Results");

    const row = await screen.findByTestId("file-row");
    expect(row.querySelector("mark")).toHaveTextContent("(b");
  });

  it("does not search for one letter", async () => {
    const { user, box } = await open("/", "Files");
    await user.type(box, "l{Enter}");

    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(address()).toBe("/");
    expect(asked).toEqual([]);
  });

  it("asks for more letters when the address has too few", async () => {
    await open("/search?q=l", "Search");
    expect(screen.getByText("Type at least 2 characters of a name.")).toBeInTheDocument();
    expect(asked).toEqual([]);
  });

  it("opens from the address, also with a number", async () => {
    const { box } = await open("/search?q=2026", "Results");
    expect(box).toHaveValue("2026");
    await waitFor(() => {
      expect(asked).toEqual(["2026"]);
    });
  });

  it("goes back to the page it started from in one step", async () => {
    const { user, box } = await open("/recent", "Recent");
    await user.type(box, "lap{Enter}");
    await screen.findByText("2 matches for lap");
    await user.type(box, "top{Enter}");
    await screen.findByText("2 matches for laptop");

    window.history.back();

    await screen.findByRole("heading", { level: 1, name: "Recent" });
    expect(box).toHaveValue("");
  });

  it("narrows the results to one kind and back", async () => {
    const { user } = await open("/search?q=laptop", "Results");
    await user.click(await screen.findByRole("button", { name: "Archives" }));
    expect(screen.getAllByTestId("file-row")).toHaveLength(1);
    expect(screen.getByTestId("file-row")).toHaveTextContent("Old Laptop.zip");

    await user.click(screen.getByRole("button", { name: "Everything" }));
    expect(screen.getAllByTestId("file-row")).toHaveLength(2);
  });

  it("says when nothing matches and clears the search", async () => {
    answer = () => results([]);
    const { user, box } = await open("/search?q=xyz", "Results");
    expect(await screen.findByText("Nothing is called “xyz”")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Clear search" }));

    await screen.findByRole("heading", { level: 1, name: "Files" });
    expect(box).toHaveValue("");
  });

  it("does not claim that nothing matches while the next search is on its way", async () => {
    let release: (response: Response) => void = () => undefined;
    answer = (q) =>
      q === "xy"
        ? results([])
        : (new Promise<Response>((resolve) => (release = resolve)) as unknown as Response);
    const { user, box } = await open("/search?q=xy", "Results");
    await screen.findByText("Nothing is called “xy”");
    await user.type(box, "z{Enter}");

    expect(await screen.findByTestId("search-skeleton")).toBeInTheDocument();
    expect(screen.queryByText(/Nothing is called/)).not.toBeInTheDocument();
    release(results(FOUND));
    expect(await screen.findAllByTestId("file-row")).toHaveLength(2);
  });

  it("shows an error with Retry", async () => {
    let fail = true;
    answer = () =>
      fail
        ? HttpResponse.json({ title: "Bad", detail: "Try later." }, { status: 503 })
        : results(FOUND);
    const { user } = await open("/search?q=laptop", "Results");
    // The query client retries once by itself, a second later.
    const alert = await screen.findByTestId("search-error", {}, { timeout: 4000 });
    expect(alert).toHaveTextContent("Could not search your files. Try later.");

    fail = false;
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await screen.findAllByTestId("file-row")).toHaveLength(2);
  });
});

describe("search in all folders", () => {
  const folder = {
    id: "f1",
    name: "Laptop receipts",
    parent_id: "d2",
    created_at: "2026-12-10T08:30:00Z",
    file_count: 3,
    size: 2048,
    path: ["Home", "Money", "2026"].map((name, index) => ({ id: `d${String(index)}`, name })),
  };

  it("shows folders first, and where each result is", async () => {
    answer = () => HttpResponse.json({ folders: [folder], items: FOUND, total: 3 });
    await open("/search?q=receipt%20laptop", "Results");

    const row = await screen.findByTestId("folder-row");
    expect(within(row).getByRole("link", { name: "Laptop receipts" })).toHaveAttribute(
      "href",
      "/folders/f1",
    );
    expect([...row.querySelectorAll("mark")].map((mark) => mark.textContent)).toEqual([
      "Laptop",
      "receipt",
    ]);
    const places = screen.getAllByTestId("found-in");
    expect(places.map((place) => place.getAttribute("href"))).toEqual([
      "/folders/d2",
      "/folders/d1",
      "/",
    ]);
    expect(places[0]).toHaveTextContent("In … / Money / 2026");
    expect(places[0]).toHaveAttribute("title", "Files / Home / Money / 2026");
    expect(screen.getByTestId("search-note")).toHaveTextContent(
      "3 matches for receipt laptop, in all folders",
    );
  });

  it("loads the matches after the first page on request", async () => {
    let offset: string | null = null;
    server.use(
      http.get("*/api/v1/search", ({ request }) => {
        offset = new URL(request.url).searchParams.get("offset");
        const items = offset ? [{ ...file("third.txt"), path: [] }] : FOUND;
        return HttpResponse.json({ folders: [], items, total: 3 });
      }),
    );
    const { user } = await open("/search?q=laptop", "Results");
    expect(await screen.findByText("Showing 2 of 3")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show more" }));

    await waitFor(() => {
      expect(screen.getAllByTestId("file-row")).toHaveLength(3);
    });
    expect(offset).toBe("2");
    expect(screen.queryByTestId("search-more")).not.toBeInTheDocument();
  });

  it("gets the focus with Ctrl+K, in any keyboard layout", async () => {
    const { user, box } = await open("/recent", "Recent");
    await user.keyboard("{Control>}[KeyK]{/Control}");
    expect(box).toHaveFocus();
  });

  it("returns to where it began when the box is cleared", async () => {
    const { user, box } = await open("/recent", "Recent");
    await user.type(box, "laptop{Enter}");
    await screen.findAllByTestId("file-row");
    await user.clear(box);

    await screen.findByRole("heading", { level: 1, name: "Recent" });
    expect(box).toHaveValue("");
  });
});

describe("Recent", () => {
  it("shows the 50 newest files, grouped by day", async () => {
    const now = Date.now();
    files = Array.from({ length: 51 }, (_, index) =>
      file(`${String(index)}.txt`, new Date(now - (index < 2 ? 0 : 5 * 86_400_000)).toISOString()),
    );
    const { user } = await open("/", "Files");
    await user.click(screen.getByRole("link", { name: "Recent" }));

    const days = await screen.findAllByTestId("recent-day");
    expect(days.map((day) => within(day).getAllByTestId("file-row").length)).toEqual([2, 48]);
    expect(screen.getAllByRole("heading", { level: 2 })[0]).toHaveTextContent("Today");
    expect(screen.getByRole("link", { name: "Recent" })).toHaveAttribute("aria-current", "page");
  });

  it("has the empty state without files", async () => {
    await open("/recent", "Recent");
    expect(await screen.findByText("No files yet")).toBeInTheDocument();
  });
});
