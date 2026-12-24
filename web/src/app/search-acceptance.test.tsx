import { cleanup, screen } from "@testing-library/react";
import { http } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";

import type { FileItem } from "@/lib/api";
import { apiAnswer, fakeFile, fakeServer, getFiles, getMe } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// QA acceptance tests for DRO-105 (ADR-010): what a quick or a careful person meets while searching.

const file = (name: string, created_at = "2026-12-10T08:30:00Z"): FileItem =>
  fakeFile(name, { created_at });
const FOUND = [
  { ...file("laptop-receipt.pdf"), path: [{ id: "d1", name: "Contracts" }] },
  { ...file("Old Laptop.zip"), path: [] },
];

const results = (items: (typeof FOUND)[number][]) =>
  apiAnswer("SearchResults", { folders: [], items, total: items.length });
let answer: (q: string) => Response = () => results([]);

fakeServer(
  getMe(),
  ...getFiles(() => []),
  http.get("*/api/v1/search", ({ request }) => {
    const q = new URL(request.url).searchParams.get("q") ?? "";
    return answer(q);
  }),
);
startSignedIn();

beforeEach(() => {
  answer = () => results(FOUND);
});

async function open(path: string, heading: string) {
  const user = openApp(path);
  await screen.findByRole("heading", { level: 1, name: heading });
  return { user, box: screen.getByRole("searchbox", { name: "Search files" }) };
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
