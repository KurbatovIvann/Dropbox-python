import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http } from "msw/http";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";
import { apiAnswer, fakeFile, fakeFolder, fakeServer, getFiles, getMe, problem } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// DRO-132: a press shows at once that it works, and a second one sends nothing.

const at = "2026-12-20T10:12:00Z";
const file = (name: string) => fakeFile(name, { size: 1, created_at: at });
let files: ReturnType<typeof file>[] = [];
let trashed: ReturnType<typeof file>[] = [];
/** Every request that changes something. It waits for `answer`. */
let sent: string[] = [];
let answer: (isOk: boolean) => void = () => undefined;

const server = fakeServer(
  getMe(),
  ...getFiles(() => files),
  http.get("*/api/v1/trash", () =>
    apiAnswer("TrashList", {
      items: trashed.map((item) => ({
        ...item,
        kind: "file" as const,
        file_count: 1,
        folder_name: null,
        trashed_at: at,
        delete_at: "2027-01-20T10:12:00Z",
        deleting: false,
      })),
    }),
  ),
  http.all("*/api/v1/*", async ({ request }) => {
    const path = new URL(request.url).pathname.replace("/api/v1", "");
    sent.push(`${request.method} ${path}`);
    const isOk = await new Promise<boolean>((resolve) => {
      answer = resolve;
    });
    if (!isOk) return problem(503, "Try later.");
    const id = path.split("/")[2] ?? "";
    if (path.endsWith("/trash")) files = files.filter((item) => item.id !== id);
    if (path.endsWith("/restore")) trashed = trashed.filter((item) => item.id !== id);
    if (path === "/folders") return apiAnswer("FolderOut", fakeFolder("trips", "Trips"));
    return apiAnswer("NodeOut", { id, kind: "file", name: id, parent_id: null });
  }),
);
startSignedIn();

beforeEach(() => {
  files = [file("a.txt"), file("b.txt")];
  trashed = [file("old.txt")];
  sent = [];
});

async function choose(user: ReturnType<typeof userEvent.setup>, name: string, action: string) {
  await user.click(await screen.findByRole("button", { name: `Actions for ${name}` }));
  await user.click(screen.getByTestId(action));
}

const names = () => screen.getAllByTestId("file-open").map((button) => button.textContent);

describe("while an action runs", () => {
  it("its button is busy, keeps its name and does not send again", async () => {
    const user = openApp("/");
    await user.click(await screen.findByTestId("new-folder"));
    const input = screen.getByTestId("item-name");
    await user.type(input, "Trips{Enter}");

    const button = screen.getByRole("button", { name: "Create folder" });
    await waitFor(() => {
      expect(button).toHaveAttribute("aria-busy", "true");
    });
    expect(button).toBeDisabled();
    expect(input).toHaveAttribute("readonly");
    expect(input).toHaveFocus();
    await user.click(button);
    await user.type(input, "{Enter}");
    expect(sent).toEqual(["POST /folders"]);

    answer(false);
    expect(await screen.findByRole("alert")).toHaveTextContent("Try later.");
    expect(button).toBeEnabled();
    expect(input).not.toHaveAttribute("readonly");
  });

  it("a new folder is on the page as soon as it is made", async () => {
    const user = openApp("/");
    await user.click(await screen.findByTestId("new-folder"));
    await user.type(screen.getByTestId("item-name"), "Trips{Enter}");
    // From now on the lists do not answer.
    server.use(http.get("*/api/v1/folders/root", () => new Promise<never>(() => undefined)));
    await waitFor(() => {
      expect(sent).toHaveLength(1);
    });
    answer(true);

    expect(await screen.findByTestId("folder-row")).toHaveTextContent("Trips");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("a file leaves for trash at once, and is back if the server refuses", async () => {
    const user = openApp("/");
    await choose(user, "a.txt", "action-trash");

    await waitFor(() => {
      expect(names()).toEqual(["b.txt"]);
    });
    expect(screen.getByTestId("notice")).toHaveTextContent("Moving “a.txt” to trash…");
    answer(false);

    await waitFor(() => {
      expect(names()).toEqual(["a.txt", "b.txt"]);
    });
    expect(screen.getByTestId("notice")).toHaveTextContent("Could not move “a.txt” to trash.");
  });

  it("a file does not come back while the lists are loaded again", async () => {
    const user = openApp("/");
    await choose(user, "a.txt", "action-trash");
    await waitFor(() => {
      expect(sent).toEqual(["POST /nodes/a.txt/trash"]);
    });
    answer(true);

    expect(await screen.findByText("“a.txt” is in trash.")).toBeInTheDocument();
    expect(names()).toEqual(["b.txt"]);
    expect(screen.getByTestId("notice-action")).toHaveTextContent("Undo");
  });

  it("a restored item leaves the trash at once, and is back if the server refuses", async () => {
    const user = openApp("/trash");
    await user.click(await screen.findByTestId("trash-restore"));

    expect(await screen.findByRole("heading", { name: "Trash is empty" })).toBeInTheDocument();
    answer(false);
    expect(await screen.findByTestId("trash-row")).toHaveTextContent("old.txt");
    expect(screen.getByTestId("notice")).toHaveTextContent("Could not restore “old.txt”.");
  });

  it("a download says that it is being prepared, and is asked for once", async () => {
    const user = openApp("/");
    await choose(user, "a.txt", "action-download");
    expect(await screen.findByText("Preparing “a.txt”…")).toBeInTheDocument();
    await choose(user, "a.txt", "action-download");
    await waitFor(() => {
      expect(sent).toEqual(["GET /files/a.txt/download"]);
    });
    answer(false);
    expect(await screen.findByText(/Could not download “a.txt”/)).toBeInTheDocument();
  });

  it("sign-out is busy until the session is over", async () => {
    let done: () => void = () => undefined;
    const auth = createMockAuthAdapter(sessionStorage);
    const signOut = vi.fn(async () => {
      await new Promise<void>((resolve) => {
        done = resolve;
      });
      await auth.signOut();
    });
    setAuthAdapter({ ...auth, signOut });
    const user = openApp("/");
    const button = await screen.findByRole("button", { name: "Sign out" });
    await user.click(button);
    expect(button).toHaveAttribute("aria-busy", "true");
    fireEvent.click(button);
    expect(signOut).toHaveBeenCalledTimes(1);

    done();
    const form = within(await screen.findByRole("form", { name: "Sign in" }));
    expect(form.getByRole("button", { name: "Sign in" })).toBeEnabled();
  });
});
