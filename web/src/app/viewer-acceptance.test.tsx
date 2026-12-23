import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { delay } from "msw";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-106 acceptance: a link to a picture works for 5 minutes, the page stays open for longer.

const SEA = {
  id: "sea",
  name: "sea.png",
  size: 1024,
  content_type: "image/png",
  created_at: "2026-12-10T08:30:00Z",
  parent_id: null,
};
const MINUTE = 60_000;

let expiry = new Map<string, number>();
const server = setupServer(
  http.get("*/api/v1/me", () => HttpResponse.json({ id: "u1", email: "ann@example.com" })),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [SEA] })),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [], files: [SEA] }),
  ),
  http.get("*/api/v1/files/sea/preview", async () => {
    await delay(100); // the picture with an old link fails before the new link is here
    const url = `https://storage.test/sea?signature=${String(expiry.size + 1)}`;
    const until = Date.now() + 5 * MINUTE;
    expiry.set(url, until);
    return HttpResponse.json({ url, expires_at: new Date(until).toISOString() });
  }),
);

class SeesEverything {
  constructor(private readonly callback: (entries: { isIntersecting: boolean }[]) => void) {}
  observe() {
    this.callback([{ isIntersecting: true }]);
  }
  disconnect() {
    // Nothing to release.
  }
}

/** What a browser does with a picture: load it, or fail when its link has expired. */
function answer(image: HTMLElement) {
  const works = Date.now() < (expiry.get(image.getAttribute("src") ?? "") ?? 0);
  if (works) fireEvent.load(image);
  else fireEvent.error(image);
}

beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterAll(() => {
  server.close();
});
beforeEach(async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  window.scrollTo = vi.fn();
  vi.stubGlobal("IntersectionObserver", SeesEverything);
  expiry = new Map();
  sessionStorage.clear();
  localStorage.clear();
  const auth = createMockAuthAdapter(sessionStorage);
  setAuthAdapter(auth);
  await auth.signIn("ann@example.com", "password-1");
  window.history.pushState({}, "", "/");
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  server.resetHandlers();
});

const later = (minutes: number) => {
  vi.setSystemTime(Date.now() + minutes * MINUTE);
};
/** Lets the requests that are on their way arrive. */
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 200)));

describe("a page that stays open for longer than its links work", () => {
  it("shows a picture again when it is opened a second time", async () => {
    const user = userEvent.setup();
    render(<App />);
    await user.click(await screen.findByRole("button", { name: "sea.png" }));
    let viewer = within(await screen.findByRole("dialog", { name: "sea.png" }));
    answer(await viewer.findByRole("img"));

    later(6);
    await user.click(viewer.getByRole("button", { name: "Close" }));
    await user.click(await screen.findByRole("button", { name: "sea.png" }));
    viewer = within(await screen.findByRole("dialog", { name: "sea.png" }));
    const first = viewer.queryByRole("img");
    if (first) answer(first);
    await settle();

    const image = await viewer.findByRole("img");
    answer(image);
    expect(viewer.queryByText("This file could not be shown.")).not.toBeInTheDocument();
    expect(image).toBeInTheDocument();
  });

  it("shows the tiles again after a look at the list", async () => {
    localStorage.setItem("komora-files-view", "grid");
    const user = userEvent.setup();
    render(<App />);
    answer(await screen.findByTestId("thumbnail"));

    later(6);
    await user.click(screen.getByRole("button", { name: /list/i }));
    await screen.findByTestId("files-table");
    await user.click(screen.getByRole("button", { name: /grid/i }));
    const first = screen.queryByTestId("thumbnail");
    if (first) answer(first);
    await settle();

    await waitFor(() => {
      expect(screen.getByTestId("thumbnail")).toBeInTheDocument();
    });
    answer(screen.getByTestId("thumbnail"));
    expect(screen.getByTestId("thumbnail")).toBeInTheDocument();
  });
});
