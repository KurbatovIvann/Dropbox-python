import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { http } from "msw/http";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { FileItem } from "@/lib/api";
import { apiAnswer, fakeFile, fakeServer, getFiles, getMe, problem } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// DRO-106: opening a file from the list, and pictures on the tiles, through the whole app.

const file = (name: string, size = 1024): FileItem => fakeFile(name, { size });
const FILES = [
  file("sea.png"),
  file("plan.pdf"),
  file("drawing.svg"),
  file("huge.jpg", 6 * 1024 * 1024),
];

let asked: string[] = [];
const server = fakeServer(
  getMe(),
  ...getFiles(() => FILES),
  http.get("*/api/v1/files/:id/preview", ({ params }) => {
    asked.push(String(params.id));
    return apiAnswer("FileLinkOut", {
      url: `https://storage.test/${String(params.id)}`,
      expires_at: "2026-12-23T16:00:00Z",
    });
  }),
);
startSignedIn();

/** Tiles come into view when a test says so. */
let comeIntoView: (() => void)[] = [];
class FakeObserver {
  constructor(private readonly callback: (entries: { isIntersecting: boolean }[]) => void) {}
  observe() {
    comeIntoView.push(() => {
      this.callback([{ isIntersecting: true }]);
    });
  }
  disconnect() {
    // Nothing to release.
  }
}

beforeEach(() => {
  vi.stubGlobal("IntersectionObserver", FakeObserver);
  Object.defineProperty(navigator, "pdfViewerEnabled", { value: true, configurable: true });
  comeIntoView = [];
  asked = [];
});
afterEach(() => {
  vi.unstubAllGlobals();
});

async function openFile(name: string) {
  const user = openApp("/");
  await user.click(await screen.findByRole("button", { name }));
  return { user, viewer: within(await screen.findByRole("dialog", { name })) };
}

describe("viewer", () => {
  it("shows a picture with its details", async () => {
    const { viewer } = await openFile("sea.png");
    expect(await viewer.findByRole("img", { name: "sea.png" })).toHaveAttribute(
      "src",
      "https://storage.test/sea.png",
    );
    const details = viewer.getByRole("complementary", { name: "Details" });
    expect(details).toHaveTextContent("KindImage");
    expect(details).toHaveTextContent("Size1.0 KB");
  });

  it("goes through the list with the arrow keys and closes on its button", async () => {
    const { user } = await openFile("sea.png");
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByRole("dialog", { name: "sea.png" })).toBeInTheDocument();
    await user.keyboard("{ArrowRight}");
    expect(screen.getByRole("dialog", { name: "plan.pdf" })).toHaveTextContent("2 of 4");
    expect(await screen.findByTestId("viewer-pdf")).toHaveAttribute(
      "src",
      "https://storage.test/plan.pdf",
    );
    await user.click(screen.getByRole("button", { name: "Previous file" }));
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "sea.png" })).toHaveFocus();
  });

  it("offers to open a PDF where the browser cannot show it in the page", async () => {
    Object.defineProperty(navigator, "pdfViewerEnabled", { value: false, configurable: true });
    const { viewer } = await openFile("plan.pdf");
    const open = await viewer.findByRole("link", { name: "Open" });
    expect(open).toHaveAttribute("href", "https://storage.test/plan.pdf");
    expect(open).toHaveAttribute("target", "_blank");
  });

  it("never asks to show an SVG", async () => {
    const { viewer } = await openFile("drawing.svg");
    expect(viewer.getByText("There is no preview for this kind of file.")).toBeInTheDocument();
    expect(viewer.getByRole("button", { name: "Download" })).toBeInTheDocument();
    expect(asked).toEqual([]);
  });

  it("says so when the picture is broken", async () => {
    const { viewer } = await openFile("sea.png");
    fireEvent.error(await viewer.findByRole("img"));
    expect(viewer.getByText("This file could not be shown.")).toBeInTheDocument();
    expect(viewer.getByRole("button", { name: "Download" })).toBeInTheDocument();
  });

  it("shows why a download did not start", async () => {
    server.use(http.get("*/api/v1/files/:id/download", () => problem(404, "File not found.")));
    const { user, viewer } = await openFile("drawing.svg");
    await user.click(viewer.getByRole("button", { name: "Download" }));
    expect(await viewer.findByRole("alert")).toHaveTextContent("File not found.");
  });
});

describe("tiles", () => {
  it("load pictures up to 5 MB, and only when they come into view", async () => {
    localStorage.setItem("komora-files-view", "grid");
    openApp();
    await screen.findByTestId("files-grid");
    expect(asked).toEqual([]);

    // One tile watches: the PDF, the SVG and the big picture keep their icons.
    expect(comeIntoView).toHaveLength(1);
    comeIntoView[0]?.();
    const picture = await screen.findByTestId("thumbnail");
    expect(picture).toHaveAttribute("src", "https://storage.test/sea.png");
    expect(asked).toEqual(["sea.png"]);

    fireEvent.error(picture);
    await waitFor(() => {
      expect(screen.queryByTestId("thumbnail")).not.toBeInTheDocument();
    });
  });
});
