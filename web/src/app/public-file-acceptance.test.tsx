import { act, screen } from "@testing-library/react";
import { http } from "msw/http";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";
import { apiAnswer, fakeServer, problem } from "@/test/api";
import { openApp } from "@/test/app";

// DRO-113 acceptance: what a visitor sees when they come back to a page that is still open.

let answer: () => Response;
fakeServer(http.get("*/api/v1/public/links/tok-1", () => answer()));

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  setAuthAdapter(createMockAuthAdapter(sessionStorage));
  answer = () =>
    apiAnswer("SharedFileOut", {
      kind: "file",
      name: "contract.pdf",
      size: 1024,
      content_type: "application/pdf",
      expires_at: "2027-12-30T12:00:00Z",
    });
});
afterEach(() => {
  vi.useRealTimers();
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
    openApp("/s/tok-1");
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
    openApp("/s/tok-1");
    await screen.findByRole("heading", { name: "contract.pdf" });

    answer = () => problem(429, "Too many requests.");
    await comeBackLater();

    expect(screen.getByTestId("public-download")).toBeEnabled();
    expect(screen.queryByText("Could not open this link.")).not.toBeInTheDocument();
  });
});
