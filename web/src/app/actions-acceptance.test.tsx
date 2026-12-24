import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";

import { ME, apiAnswer, fakeFile, fakeFolder, fakeServer, problem } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// QA acceptance tests for DRO-132 (ADR-010): pressing things while a slow server is still busy.

const at = "2026-12-20T10:12:00Z";
const file = (name: string) => ({ ...fakeFile(name, { size: 1, created_at: at }), path: [] });
const TRIPS = fakeFolder("trips", "Trips", { created_at: at });

let files: ReturnType<typeof file>[];
let sent: string[];
/** Changes wait here until a test answers them. */
let waiting: Map<string, (response: Response) => void>;
let listsAnswer: boolean;

fakeServer(
  http.get("*/api/v1/*", ({ request }) => {
    if (!listsAnswer) return new Promise<Response>(() => undefined);
    const path = new URL(request.url).pathname.replace("/api/v1", "");
    if (path === "/me") return apiAnswer("Me", ME);
    if (path === "/files") return apiAnswer("FileList", { items: files });
    if (path === "/search")
      return apiAnswer("SearchResults", { folders: [], items: files, total: files.length });
    const isRoot = path === "/folders/root";
    return apiAnswer("FolderContentsOut", {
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
startSignedIn();
beforeEach(() => {
  files = [file("a.txt"), file("b.txt"), file("c.txt")];
  sent = [];
  waiting = new Map();
  listsAnswer = true;
});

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
const refused = () => problem(503, "Try later.");
const names = () => screen.queryAllByTestId("file-open").map((button) => button.textContent);

describe("on a slow server", () => {
  it("a file put in trash from the search is gone from Files too, before its list loads", async () => {
    const user = openApp("/");
    await screen.findAllByTestId("file-open");
    await user.type(screen.getByRole("searchbox"), "txt{Enter}");
    await screen.findByRole("heading", { level: 1, name: "Results" });
    await choose(user, "a.txt", "action-trash");
    files = files.slice(1);
    await answer("a.txt/trash", new HttpResponse(null, { status: 204 }));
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
    const user = openApp("/");
    await choose(user, "a.txt", "action-trash");
    await choose(user, "b.txt", "action-trash");
    await waitFor(() => {
      expect(names()).toEqual(["c.txt"]);
    });

    files = [file("a.txt"), file("c.txt")];
    await answer("b.txt/trash", new HttpResponse(null, { status: 204 }));
    await answer("a.txt/trash", refused());

    await waitFor(() => {
      expect(names()).toEqual(["a.txt", "c.txt"]);
    });
    expect(sent).toEqual(["a.txt/trash", "b.txt/trash"]);
  });

  it("a move cannot be changed or sent again while it runs, and a refusal gives it back", async () => {
    const user = openApp("/");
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
