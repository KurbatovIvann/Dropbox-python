import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter, MOCK_CODE } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-112 acceptance: a token that still says "not confirmed", and a browser that refuses to copy.

const ANN = "ann@example.com";
const FILM = {
  id: "film",
  name: "film.mp4",
  size: 1024,
  content_type: "video/mp4",
  created_at: "2026-12-11T08:30:00Z",
  parent_id: null,
};
const LINK = {
  ...FILM,
  id: "l1",
  node_id: "film",
  token: "tok-1",
  expires_at: "2026-12-30T08:30:00Z",
  download_count: 0,
  max_downloads: 100,
  paused: false,
};
const ADDRESS = `${window.location.origin}/s/tok-1`;

/** What the API reads from the token, not what the account is by now. */
const saysConfirmed = (request: Request) =>
  request.headers.get("Authorization")?.endsWith(".confirmed") ?? false;

let made = 0;
let meSaysConfirmed = false;
const server = setupServer(
  http.get("*/api/v1/me", () =>
    HttpResponse.json({ id: "u1", email: ANN, email_verified: meSaysConfirmed }),
  ),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: [FILM] })),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [], files: [FILM] }),
  ),
  http.get("*/api/v1/links", () => HttpResponse.json({ items: made ? [LINK] : [] })),
  http.post("*/api/v1/nodes/film/link", ({ request }) => {
    if (!saysConfirmed(request)) {
      return HttpResponse.json(
        { title: "Verify your email to share", status: 403, code: "email_not_verified" },
        { status: 403, headers: { "Content-Type": "application/problem+json" } },
      );
    }
    made += 1;
    return HttpResponse.json(LINK, { status: 201 });
  }),
);
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterAll(() => {
  server.close();
});

/** Like Neon Auth: the token stays as it was until a new one is asked for. */
function signIn(confirmed: boolean) {
  sessionStorage.setItem("dbx-auth-mock-session", ANN);
  if (!confirmed) {
    sessionStorage.setItem("dbx-auth-mock-unverified", JSON.stringify({ [ANN]: "usable" }));
  }
  const mock = createMockAuthAdapter(sessionStorage);
  const suffix = () => (sessionStorage.getItem("dbx-auth-mock-unverified") ? "" : ".confirmed");
  let token = `mock.${suffix()}`;
  setAuthAdapter({
    ...mock,
    async getSession(options) {
      const session = await mock.getSession();
      if (options?.forceRefresh) token = `mock.${suffix()}`;
      return session && { ...session, token };
    },
  });
}

beforeEach(() => {
  window.scrollTo = vi.fn();
  made = 0;
  meSaysConfirmed = false;
  sessionStorage.clear();
  localStorage.clear();
});
afterEach(() => {
  vi.restoreAllMocks();
  server.resetHandlers();
  window.history.pushState({}, "", "/");
});

async function share() {
  const user = userEvent.setup();
  render(<App />);
  await user.click(await screen.findByTestId("item-menu"));
  await user.click(await screen.findByRole("button", { name: "Share link" }));
  const dialog = within(await screen.findByRole("dialog", { name: "Share link" }));
  return { user, dialog };
}

describe("sharing", () => {
  it.each([
    ["the account says so", false],
    ["only the API says so", true],
  ])("asks for the code when %s, then uses a fresh token", async (_, meIsAhead) => {
    meSaysConfirmed = meIsAhead;
    signIn(false);
    const { user, dialog } = await share();
    await user.click(dialog.getByTestId("share-create"));

    await user.type(await dialog.findByTestId("share-code"), `${MOCK_CODE}{Enter}`);

    expect(await dialog.findByTestId("share-address")).toHaveValue(ADDRESS);
    expect(made).toBe(1);
  });

  it("shows the link when the browser refuses to copy it, and does not say it did", async () => {
    meSaysConfirmed = true;
    signIn(true);
    const { user, dialog } = await share();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(new Error("NotAllowedError"));
    await user.click(dialog.getByTestId("share-create"));

    expect(await dialog.findByTestId("share-address")).toHaveValue(ADDRESS);
    expect(dialog.getByTestId("link-copy")).toHaveTextContent(/^Copy$/);
    expect(made).toBe(1);
  });
});
