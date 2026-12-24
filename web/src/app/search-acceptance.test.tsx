import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { FileItem } from "@/lib/api";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// QA acceptance tests for DRO-105 (ADR-010): what a quick or a careful person meets while searching.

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

const results = (items: (typeof FOUND)[number][]) =>
  HttpResponse.json({ folders: [], items, total: items.length });
let answer: (q: string) => Response = () => results([]);

const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [] })),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [], files: [] }),
  ),
  http.get("*/api/v1/search", ({ request }) => {
    const q = new URL(request.url).searchParams.get("q") ?? "";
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
  answer = () => results(FOUND);
  const adapter = createMockAuthAdapter(sessionStorage);
  await adapter.signIn("ann@example.com", "any-password");
  setAuthAdapter(adapter);
});
afterEach(() => {
  window.history.pushState({}, "", "/");
});

async function open(path: string, heading: string) {
  window.history.pushState({}, "", path);
  render(<App />);
  await screen.findByRole("heading", { level: 1, name: heading });
  return { user: userEvent.setup(), box: screen.getByRole("searchbox", { name: "Search files" }) };
}

const address = () => window.location.pathname + window.location.search;

describe("searching", () => {
  it("does not pull a person back who left before the search began", async () => {
    const { user, box } = await open("/", "Files");
    await user.type(box, "lap");
    await user.click(screen.getByRole("link", { name: "Recent" }));

    await new Promise((resolve) => setTimeout(resolve, 500));

    expect(address()).toBe("/recent");
    expect(screen.getByRole("heading", { level: 1, name: "Recent" })).toBeInTheDocument();
  });

  it.each(["true", "null", "2026", '"q"', "a&b=c#d", "50%"])(
    "searches for %s as it is typed, also after a reload",
    async (text) => {
      let asked = "";
      answer = (q) => {
        asked = q;
        return results(FOUND);
      };
      const { user, box } = await open("/", "Files");
      await user.click(box);
      await user.paste(text);
      await user.keyboard("{Enter}");
      await screen.findByText(`2 matches for ${text}`);
      expect(asked).toBe(text);

      const saved = address() + window.location.hash;
      cleanup();
      const { box: again } = await open(saved, "Results");
      expect(again).toHaveValue(text);
    },
  );
});
