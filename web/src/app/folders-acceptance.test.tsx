import { screen, waitFor, within } from "@testing-library/react";
import { http } from "msw/http";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { apiAnswer, fakeFolder, fakeServer, getFiles, getMe, problem } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// Acceptance tests for DRO-103, written by the independent reviewer from the issue's criteria.

const WORK = fakeFolder("work", "Work");

let uploads: { name: string; parent_id?: string | null }[] = [];
let release: () => void = () => undefined;

fakeServer(
  getMe(),
  ...getFiles(
    () => [],
    () => [WORK],
  ),
  http.get("*/api/v1/folders/work", () =>
    apiAnswer("FolderContentsOut", {
      breadcrumbs: [{ id: "work", name: "Work" }],
      folders: [],
      files: [],
    }),
  ),
  http.post("*/api/v1/uploads", async ({ request }) => {
    uploads.push((await request.json()) as (typeof uploads)[number]);
    // The first one waits, so the second is still in the queue when the person leaves the folder.
    if (uploads.length === 1)
      await new Promise<void>((resolve) => {
        release = resolve;
      });
    return problem(409, "Not enough space left.");
  }),
);
startSignedIn();

beforeEach(() => {
  uploads = [];
});
afterEach(() => {
  release();
});

describe("folders", () => {
  it("get every file picked inside them, also after the person has left", async () => {
    const user = openApp("/folders/work");
    await screen.findByRole("heading", { level: 1, name: "Work" });
    await user.upload(screen.getByTestId("upload-input"), [
      new File(["a"], "a.txt"),
      new File(["b"], "b.txt"),
    ]);
    await waitFor(() => {
      expect(uploads).toHaveLength(1);
    });

    const crumbs = within(screen.getByRole("navigation", { name: "Breadcrumbs" }));
    await user.click(crumbs.getByRole("link", { name: "Files" }));
    await screen.findByRole("heading", { level: 1, name: "Files" });
    release();

    await waitFor(() => {
      expect(uploads.map(({ name, parent_id }) => [name, parent_id])).toEqual([
        ["a.txt", "work"],
        ["b.txt", "work"],
      ]);
    });
  });

  it("take no file that is picked at the top level after leaving one", async () => {
    const user = openApp("/folders/work");
    await user.click(await screen.findByRole("link", { name: "Files", current: false }));
    await screen.findByRole("heading", { level: 1, name: "Files" });
    await user.upload(screen.getByTestId("upload-input"), new File(["c"], "c.txt"));

    await waitFor(() => {
      expect(uploads).toHaveLength(1);
    });
    expect(uploads[0]?.parent_id ?? null).toBeNull();
  });
});
