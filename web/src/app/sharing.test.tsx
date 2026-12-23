import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { FileItem } from "@/lib/api";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter, MOCK_CODE } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-112: public links through the whole app, against an API that remembers them.

const FILM: FileItem = {
  id: "film",
  name: "film.mp4",
  size: 1024,
  content_type: "video/mp4",
  created_at: "2026-12-11T08:30:00Z",
  parent_id: null,
};
const LINK = {
  id: "l1",
  token: "tok-1",
  node_id: "film",
  name: "film.mp4",
  size: 1024,
  content_type: "video/mp4",
  created_at: "2026-12-23T08:30:00Z",
  expires_at: "2026-12-30T08:30:00Z",
  download_count: 3,
  max_downloads: 100,
  paused: false,
};
const ADDRESS = `${window.location.origin}/s/tok-1`;

let links: (typeof LINK)[] = [];
let asked: unknown[] = [];
let isVerified = true;
const problem = (status: number, detail: string, code?: string) =>
  HttpResponse.json(
    { title: "Problem", status, detail, code },
    { status, headers: { "Content-Type": "application/problem+json" } },
  );

const server = setupServer(
  http.get("*/api/v1/me", () =>
    HttpResponse.json({ id: "u1", email: "ann@example.com", email_verified: isVerified }),
  ),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [FILM] })),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [], files: [FILM] }),
  ),
  http.get("*/api/v1/links", () => HttpResponse.json({ items: links })),
  http.post("*/api/v1/nodes/film/link", async ({ request }) => {
    asked.push(await request.json());
    links = [LINK];
    return HttpResponse.json(LINK, { status: 201 });
  }),
  http.delete("*/api/v1/links/l1", () => {
    links = [];
    return new HttpResponse(null, { status: 204 });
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
  links = [];
  asked = [];
  isVerified = true;
  sessionStorage.clear();
  localStorage.clear();
  const auth = createMockAuthAdapter(sessionStorage);
  setAuthAdapter(auth);
  await auth.signIn("ann@example.com", "password-1");
});
afterEach(() => {
  server.resetHandlers();
  window.history.pushState({}, "", "/");
});

function open(path: string) {
  window.history.pushState({}, "", path);
  const user = userEvent.setup();
  render(<App />);
  return user;
}

async function openShare(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByTestId("item-menu"));
  await user.click(await screen.findByRole("button", { name: "Share link" }));
  return screen.findByRole("dialog", { name: /^(Share link|Confirm)/ });
}

describe("sharing a file", () => {
  it("creates a link for the chosen time and copies it", async () => {
    const user = open("/");
    const dialog = await openShare(user);
    expect(within(dialog).getByRole("radio", { name: "7 days" })).toBeChecked();

    await user.click(within(dialog).getByRole("radio", { name: "30 days" }));
    await user.click(within(dialog).getByTestId("share-create"));

    expect(await within(dialog).findByTestId("share-address")).toHaveValue(ADDRESS);
    expect(asked).toEqual([{ days: 30 }]);
    expect(await navigator.clipboard.readText()).toBe(ADDRESS);
    expect(within(dialog).getByTestId("link-copy")).toHaveTextContent("Copied");
  });

  it("shows the link a file already has, and turns it off", async () => {
    links = [LINK];
    const user = open("/");
    const dialog = await openShare(user);
    expect(await within(dialog).findByTestId("share-address")).toHaveValue(ADDRESS);

    await user.click(within(dialog).getByTestId("share-off"));

    expect(await within(dialog).findByTestId("share-create")).toBeEnabled();
    expect(links).toEqual([]);
  });

  it("says why a link could not be made", async () => {
    server.use(
      http.post("*/api/v1/nodes/film/link", () => problem(409, "You have 50 active links.")),
    );
    const user = open("/");
    const dialog = await openShare(user);
    await user.click(within(dialog).getByTestId("share-create"));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("You have 50 active links.");
  });

  it("first asks an unconfirmed account for the code from its email", async () => {
    isVerified = false;
    sessionStorage.setItem(
      "dbx-auth-mock-unverified",
      JSON.stringify({ "ann@example.com": "usable" }),
    );
    const user = open("/");
    const dialog = await openShare(user);
    await user.click(within(dialog).getByTestId("share-create"));

    const code = await within(dialog).findByTestId("share-code");
    expect(code).toHaveFocus();
    await user.type(code, "000000{Enter}");
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("wrong or expired");
    expect(asked).toEqual([]);

    await user.clear(code);
    isVerified = true;
    await user.type(code, `${MOCK_CODE}{Enter}`);
    expect(await within(dialog).findByTestId("share-address")).toHaveValue(ADDRESS);
    expect(asked).toEqual([{ days: 7 }]);
  });

  it("does not ask for a new code when only making the link failed", async () => {
    isVerified = false;
    sessionStorage.setItem(
      "dbx-auth-mock-unverified",
      JSON.stringify({ "ann@example.com": "usable" }),
    );
    server.use(
      http.post("*/api/v1/nodes/film/link", () => problem(503, "Try again shortly."), {
        once: true,
      }),
    );
    const user = open("/");
    const dialog = await openShare(user);
    await user.click(within(dialog).getByTestId("share-create"));
    await user.type(await within(dialog).findByTestId("share-code"), `${MOCK_CODE}{Enter}`);
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("Try again shortly.");

    await user.click(within(dialog).getByTestId("share-confirm"));
    expect(await within(dialog).findByTestId("share-address")).toHaveValue(ADDRESS);
  });
});

describe("shared links page", () => {
  it("lists the links, copies one and turns it off", async () => {
    links = [LINK];
    const user = open("/links");
    const row = await screen.findByTestId("link-row");
    expect(screen.getByTestId("links-summary")).toHaveTextContent("1 active link");
    expect(row).toHaveTextContent("3 downloads");

    await user.click(within(row).getByRole("button", { name: "Copy the link to film.mp4" }));
    expect(await navigator.clipboard.readText()).toBe(ADDRESS);

    await user.click(within(row).getByRole("button", { name: "Turn off the link to film.mp4" }));
    expect(await screen.findByRole("heading", { name: "No shared links" })).toBeInTheDocument();
    expect(screen.getByText("The link to “film.mp4” no longer works.")).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1 })).toHaveFocus();
    });
  });

  it("marks a paused link and keeps a link that could not be turned off", async () => {
    links = [{ ...LINK, paused: true }];
    server.use(http.delete("*/api/v1/links/l1", () => problem(503, "Try again shortly.")));
    const user = open("/links");
    const row = await screen.findByTestId("link-row");
    expect(row).toHaveTextContent("Paused");

    await user.click(within(row).getByTestId("link-off"));
    expect(await screen.findByText(/Try again shortly\./)).toBeInTheDocument();
    expect(screen.getByTestId("link-row")).toBeInTheDocument();
  });

  it("marks a link that has reached its downloads, and the dialog says what to do", async () => {
    links = [{ ...LINK, download_count: 100 }];
    const user = open("/links");
    expect(await screen.findByTestId("link-row")).toHaveTextContent("Used up");
    await user.click(screen.getByRole("link", { name: "Files" }));
    const dialog = await openShare(user);
    expect(await within(dialog).findByText(/Turn it off to make a new one/)).toBeInTheDocument();
  });

  it("offers to try again when the list does not load", async () => {
    server.use(http.get("*/api/v1/links", () => problem(403, "Broken."), { once: true }));
    const user = open("/links");
    await user.click(await screen.findByTestId("links-retry"));
    expect(await screen.findByRole("heading", { name: "No shared links" })).toBeInTheDocument();
  });
});
