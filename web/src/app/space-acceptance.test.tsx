import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import type { FileItem } from "@/lib/api";
import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-110 acceptance: whose space is shown, and what happens after the hourly limit.

const MB = 1024 * 1024;
const ANN = "ann@example.com";
const BOB = "bob@example.com";

const file = (name: string, size: number): FileItem => ({
  id: name,
  name,
  size,
  content_type: "video/mp4",
  created_at: "2026-12-11T08:30:00Z",
  parent_id: null,
});

let email = ANN;
const server = setupServer(
  http.get("*/api/v1/me", () =>
    HttpResponse.json({
      id: email,
      email,
      email_verified: true,
      quota_bytes: 250 * MB,
      used_bytes: (email === ANN ? 100 : 7) * MB,
      reserved_bytes: 0,
    }),
  ),
  http.get("*/api/v1/files", () => HttpResponse.json({ items: mine() })),
  http.get("*/api/v1/folders/root", () =>
    HttpResponse.json({ breadcrumbs: [], folders: [], files: mine() }),
  ),
);
const mine = () => [email === ANN ? file("ann.mp4", 100 * MB) : file("bob.mp4", 7 * MB)];

beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterAll(() => {
  server.close();
});
beforeEach(async () => {
  window.scrollTo = vi.fn();
  email = ANN;
  sessionStorage.clear();
  localStorage.clear();
  const auth = createMockAuthAdapter(sessionStorage);
  setAuthAdapter(auth);
  await auth.signIn(ANN, "password-1");
});
afterEach(() => {
  server.resetHandlers();
  window.history.pushState({}, "", "/");
});

describe("space", () => {
  it("of one account is never shown to the next one in the same tab", async () => {
    render(<App />);
    expect(await screen.findByText("ann.mp4")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: /sign out/i }));
    await waitFor(() => {
      expect(window.location.pathname).toBe("/sign-in");
    });

    email = BOB;
    const seen: string[] = [];
    const watch = new MutationObserver(() => seen.push(document.body.textContent));
    watch.observe(document.body, { childList: true, subtree: true, characterData: true });
    await user.type(await screen.findByLabelText(/email/i), BOB);
    await user.type(screen.getByLabelText(/password/i, { selector: "input" }), "password-1");
    await user.click(screen.getByRole("button", { name: /^sign in$/i }));

    await waitFor(() => {
      expect(screen.getByTestId("files-summary")).toHaveTextContent("1 file, 7.0 MB of 250 MB");
    });
    watch.disconnect();
    expect(seen.filter((text) => text.includes("ann.mp4"))).toEqual([]);
    expect(seen.filter((text) => text.includes("100 MB of"))).toEqual([]);
  });
});
