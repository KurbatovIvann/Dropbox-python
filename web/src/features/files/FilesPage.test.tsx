import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { FileItem } from "@/lib/api";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { FilesPage } from "./FilesPage";
import { addUploadedFile, filesQueryKey } from "./queries";

const server = setupServer();
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterEach(() => {
  server.resetHandlers();
});
afterAll(() => {
  server.close();
});

const FILES: FileItem[] = [
  {
    id: "f2",
    name: "report.pdf",
    size: 2_457_600,
    content_type: "application/pdf",
    created_at: "2026-12-13T10:15:00Z",
    parent_id: null,
  },
  {
    id: "f1",
    name: "notes.txt",
    size: 1024,
    content_type: "text/plain",
    created_at: "2026-12-10T08:30:00Z",
    parent_id: null,
  },
];

/** Files at the top level, as the list of all files and as the contents of the root. */
function serve(files: () => FileItem[]) {
  server.use(
    http.get("*/api/v1/files", () => HttpResponse.json({ items: files() })),
    http.get("*/api/v1/folders/root", () =>
      HttpResponse.json({ breadcrumbs: [], folders: [], files: files() }),
    ),
  );
}

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <FilesPage onOpen={vi.fn()} onShare={vi.fn()} />
    </QueryClientProvider>,
  );
  return { queryClient, user: userEvent.setup() };
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.setItem("dbx-auth-mock-session", "ann@example.com");
  setAuthAdapter(createMockAuthAdapter(sessionStorage));
});

describe("FilesPage", () => {
  it("shows a skeleton while loading, then the files in API order", async () => {
    serve(() => FILES);
    renderPage();

    expect(screen.getByTestId("files-skeleton")).toBeInTheDocument();
    const rows = await screen.findAllByTestId("file-row");

    expect(rows.map((row) => within(row).getAllByRole("cell")[0]?.textContent)).toEqual([
      "report.pdf",
      "notes.txt",
    ]);
    expect(rows[0]).toHaveTextContent("2.3 MB");
    expect(rows[0]?.querySelector("time")).toHaveAttribute("datetime", "2026-12-13T10:15:00Z");
    expect(screen.queryByTestId("files-skeleton")).not.toBeInTheDocument();
  });

  it("sends the bearer token", async () => {
    let auth: string | null = null;
    serve(() => []);
    server.use(
      http.get("*/api/v1/folders/root", ({ request }) => {
        auth = request.headers.get("Authorization");
        return HttpResponse.json({ breadcrumbs: [], folders: [], files: [] });
      }),
    );
    renderPage();

    await screen.findByText("No files yet");
    expect(auth).toBe("Bearer mock.ann@example.com");
  });

  it("shows the empty state with the actions still there", async () => {
    serve(() => []);
    renderPage();

    expect(await screen.findByText("No files yet")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "New folder" })).toBeInTheDocument();
  });

  it("shows an error with Retry, and Retry loads the list", async () => {
    let fail = true;
    serve(() => FILES);
    server.use(
      http.get("*/api/v1/folders/root", () =>
        fail
          ? HttpResponse.json(
              { title: "Service Unavailable", status: 503, detail: "Database is down." },
              { status: 503, headers: { "Content-Type": "application/problem+json" } },
            )
          : HttpResponse.json({ breadcrumbs: [], folders: [], files: FILES }),
      ),
    );
    const { user } = renderPage();

    const alert = await screen.findByTestId("files-error");
    expect(alert).toHaveTextContent("Could not load your files. Database is down.");

    fail = false;
    await user.click(within(alert).getByRole("button", { name: "Retry" }));

    expect(await screen.findAllByTestId("file-row")).toHaveLength(2);
    expect(screen.queryByTestId("files-error")).not.toBeInTheDocument();
  });

  it("puts an uploaded file on top at once", async () => {
    serve(() => FILES);
    const { queryClient } = renderPage();
    await screen.findAllByTestId("file-row");

    const uploaded: FileItem = { ...FILES[1], id: "f3", name: "new.png" } as FileItem;
    const pending = addUploadedFile(queryClient, uploaded);

    expect(queryClient.getQueryData<FileItem[]>(filesQueryKey)?.[0]?.name).toBe("new.png");
    await pending;
  });

  it("does not make up a list of files from an upload alone", async () => {
    const queryClient = new QueryClient();
    await addUploadedFile(queryClient, { ...FILES[0] } as FileItem);

    expect(queryClient.getQueryData(filesQueryKey)).toBeUndefined();
  });

  it("sums up the files, in the singular for one", async () => {
    let items = FILES;
    serve(() => items);
    const { queryClient } = renderPage();
    expect(await screen.findByTestId("files-summary")).toHaveTextContent("2 files, 2.3 MB");

    items = FILES.slice(1);
    await queryClient.invalidateQueries();

    await waitFor(() => {
      expect(screen.getByTestId("files-summary")).toHaveTextContent("1 file, 1.0 KB");
    });
  });

  it("shows no summary and no strip without files", async () => {
    serve(() => []);
    renderPage();
    await screen.findByText("No files yet");

    expect(screen.queryByTestId("files-summary")).not.toBeInTheDocument();
    expect(screen.queryByTestId("storage-strip")).not.toBeInTheDocument();
  });

  it("narrows the list to one kind, and a second click shows everything", async () => {
    const photo = { ...FILES[0], id: "f3", name: "ridge.png" } as FileItem;
    serve(() => [...FILES, photo]);
    const { user } = renderPage();
    const images = await screen.findByRole("button", { name: "Images 2.3 MB" });
    expect(screen.getByRole("img", { name: /Images 2\.3 MB, Documents 2\.3 MB/ })).toBeVisible();

    await user.click(images);
    expect(images).toHaveAttribute("aria-pressed", "true");
    expect(screen.getAllByTestId("file-row")).toHaveLength(1);
    expect(screen.getByTestId("file-row")).toHaveTextContent("ridge.png");

    await user.click(images);
    expect(screen.getAllByTestId("file-row")).toHaveLength(3);
  });

  it("shows everything again when the last file of the chosen kind is gone", async () => {
    const photo = { ...FILES[0], id: "f3", name: "ridge.png" } as FileItem;
    let items = [...FILES, photo];
    serve(() => items);
    const { queryClient, user } = renderPage();
    await user.click(await screen.findByRole("button", { name: /^Images/ }));

    items = FILES;
    await queryClient.invalidateQueries();

    await waitFor(() => {
      expect(screen.getAllByTestId("file-row")).toHaveLength(2);
    });
  });

  it("switches to the grid and remembers it", async () => {
    serve(() => FILES);
    const { user } = renderPage();
    await user.click(await screen.findByRole("button", { name: "Grid view" }));
    expect(screen.getAllByTestId("file-tile")).toHaveLength(2);
    expect(screen.queryByTestId("files-table")).not.toBeInTheDocument();

    cleanup();
    renderPage();

    expect(await screen.findAllByTestId("file-tile")).toHaveLength(2);
    expect(screen.getByRole("button", { name: "Grid view" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
});
