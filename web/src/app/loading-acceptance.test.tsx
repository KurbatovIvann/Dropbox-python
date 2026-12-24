import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";

import { ME, apiAnswer, fakeFolder, fakeServer, problem } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// QA acceptance tests for DRO-131 (ADR-010): a slow server, and one that answers badly in the end.

const at = "2026-12-20T10:12:00Z";
const WORK = fakeFolder("work", "Work", { created_at: at });

/** The answer of a path; a path that is not here never answers. */
let answers: Record<string, () => Response>;
fakeServer(
  http.get("*/api/v1/*", async ({ request }) => {
    const path = new URL(request.url).pathname.replace("/api/v1", "");
    return answers[path]?.() ?? new Promise<Response>(() => undefined);
  }),
);
startSignedIn();

beforeEach(() => {
  answers = {
    "/me": () => apiAnswer("Me", ME),
    "/files": () => apiAnswer("FileList", { items: [] }),
    "/folders/root": () =>
      apiAnswer("FolderContentsOut", { breadcrumbs: [], folders: [WORK], files: [] }),
  };
});

describe("while the server takes its time", () => {
  it.each([
    ["Recent", "Loading files"],
    ["Shared links", "Loading links"],
    ["Trash", "Loading trash"],
  ])("%s shows its title and what it is waiting for", async (name, label) => {
    delete answers["/files"];
    openApp("/");
    await userEvent.click(await screen.findByRole("link", { name }));

    expect(await screen.findByRole("heading", { level: 1, name })).toBeInTheDocument();
    expect(screen.getByRole("status", { name: label })).toBeInTheDocument();
  });

  it("the actions of a folder that still loads are there already", async () => {
    openApp("/");
    await userEvent.click(await screen.findByRole("link", { name: "Work" }));
    await screen.findByRole("heading", { level: 1, name: "Work" });

    expect(screen.getByRole("button", { name: "New folder" })).toBeEnabled();
    expect(screen.getByTestId("upload-button")).toHaveAttribute("title", "Upload to Work");
  });

  it("a folder that is gone says so, instead of loading for ever", async () => {
    answers["/folders/work"] = () => problem(404, "Not found.");
    openApp("/");
    await userEvent.click(await screen.findByRole("link", { name: "Work" }));

    await waitFor(() => {
      expect(screen.queryByTestId("files-skeleton")).not.toBeInTheDocument();
    });
    expect(within(screen.getByRole("main")).getByRole("heading", { level: 2 })).toBeVisible();
  });

  it("search waits like every other page: nothing flashes when the answer is fast", async () => {
    openApp("/search?q=plan");

    expect(await screen.findByTestId("search-skeleton")).toHaveClass("animate-appear");
  });
});
