import { screen, waitFor, within } from "@testing-library/react";
import { http } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";

import { apiAnswer, fakeFile, fakeFolder, fakeServer, getMe, problem } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// QA acceptance tests for DRO-123 (ADR-010): searching all folders from inside one of them.

const work = { id: "work", name: "Work" };
const file = (name: string) => ({ ...fakeFile(name, { parent_id: "work" }), path: [work] });
const folder = { ...fakeFolder("work", "Work"), path: [] };
let next: () => Response;

fakeServer(
  getMe(),
  http.get("*/api/v1/files", () => apiAnswer("FileList", { items: [] })),
  http.get("*/api/v1/folders/:id", ({ params }) =>
    apiAnswer("FolderContentsOut", {
      breadcrumbs: params.id === "root" ? [] : [work],
      folders: [],
      files: [],
    }),
  ),
  http.get("*/api/v1/search", ({ request }) =>
    new URL(request.url).searchParams.has("offset")
      ? next()
      : apiAnswer("SearchResults", { folders: [folder], items: [file("work 1.txt")], total: 3 }),
  ),
);
startSignedIn();
beforeEach(() => {
  next = () => apiAnswer("SearchResults", { folders: [], items: [file("work 2.txt")], total: 3 });
});

async function searchFromWork() {
  const user = openApp("/folders/work");
  await screen.findByRole("heading", { level: 1, name: "Work" });
  await user.keyboard("{Control>}[KeyK]{/Control}");
  await user.keyboard("work{Enter}");
  await screen.findByTestId("folder-row");
  return user;
}

describe("searching all folders from inside one", () => {
  it("opens a found folder with an empty box, and Back returns to the results", async () => {
    const user = await searchFromWork();
    await user.click(within(screen.getByTestId("folder-row")).getByRole("link", { name: "Work" }));
    await screen.findByRole("heading", { level: 1, name: "Work" });
    expect(screen.getByRole("searchbox")).toHaveValue("");

    window.history.back();
    await screen.findByRole("heading", { level: 1, name: "Results" });
    expect(screen.getByRole("searchbox")).toHaveValue("work");
  });

  it("goes back to that folder when the box is cleared", async () => {
    const user = await searchFromWork();
    await user.clear(screen.getByRole("searchbox"));

    await screen.findByRole("heading", { level: 1, name: "Work" });
    expect(window.location.pathname).toBe("/folders/work");
  });

  it("keeps the results when the next page fails, and can try again", async () => {
    const good = next;
    next = () => problem(503, "Unavailable.");
    const user = await searchFromWork();
    await user.click(screen.getByRole("button", { name: "Show more" }));

    const alert = await screen.findByRole("alert", undefined, { timeout: 10_000 });
    expect(alert).toBeVisible();
    expect(screen.getByTestId("file-row")).toBeInTheDocument();

    next = good;
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Show more" })).toBeEnabled();
    });
    await user.click(screen.getByRole("button", { name: "Show more" }));
    await waitFor(() => {
      expect(screen.getAllByTestId("file-row")).toHaveLength(2);
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  }, 15_000);
});
