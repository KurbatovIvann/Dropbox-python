import { act, render, screen } from "@testing-library/react";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-113 acceptance: what a visitor sees when they come back to a page that is still open.

let answer: () => Response;
const problem = (status: number, detail: string) =>
  HttpResponse.json(
    { title: "Problem", status, detail },
    { status, headers: { "Content-Type": "application/problem+json" } },
  );
const server = setupServer(http.get("*/api/v1/public/links/tok-1", () => answer()));

beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterAll(() => {
  server.close();
});
beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  window.scrollTo = vi.fn();
  sessionStorage.clear();
  setAuthAdapter(createMockAuthAdapter(sessionStorage));
  answer = () =>
    HttpResponse.json({
      kind: "file",
      name: "contract.pdf",
      size: 1024,
      content_type: "application/pdf",
      expires_at: "2027-12-30T12:00:00Z",
    });
  window.history.pushState({}, "", "/s/tok-1");
});
afterEach(() => {
  vi.useRealTimers();
  window.history.pushState({}, "", "/");
});

async function comeBackLater() {
  vi.setSystemTime(Date.now() + 5 * 60_000);
  await act(async () => {
    window.dispatchEvent(new Event("visibilitychange"));
    await new Promise((resolve) => setTimeout(resolve, 100));
  });
}

describe("an open page of a shared file", () => {
  it("stops offering the file once the link is turned off", async () => {
    render(<App />);
    await screen.findByRole("heading", { name: "contract.pdf" });

    answer = () => problem(404, "This link does not work.");
    await comeBackLater();

    expect(
      await screen.findByRole("heading", { name: "This link no longer works" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "contract.pdf" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("public-download")).not.toBeInTheDocument();
  });

  it("keeps the file when only asking again failed", async () => {
    render(<App />);
    await screen.findByRole("heading", { name: "contract.pdf" });

    answer = () => problem(429, "Too many requests.");
    await comeBackLater();

    expect(screen.getByTestId("public-download")).toBeEnabled();
    expect(screen.queryByText("Could not open this link.")).not.toBeInTheDocument();
  });
});
