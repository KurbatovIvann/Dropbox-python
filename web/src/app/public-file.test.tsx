import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw/http";
import { setupServer } from "msw/node";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

import { setAuthAdapter } from "@/lib/auth";
import { createMockAuthAdapter } from "@/lib/auth-mock";

import { App } from "./App";

// DRO-113: a shared file for someone without an account, through the whole app.

const FILE = {
  kind: "file",
  name: "ridge.jpg",
  size: 3 * 1024 * 1024,
  content_type: "image/jpeg",
  expires_at: "2026-12-30T12:00:00Z",
};
const problem = (status: number, detail: string) =>
  HttpResponse.json(
    { title: "Problem", status, detail },
    { status, headers: { "Content-Type": "application/problem+json" } },
  );

let file = FILE;
let requests: Request[] = [];
let reported: unknown[] = [];
const server = setupServer(
  http.get("*/api/v1/public/links/tok-1", () => HttpResponse.json(file)),
  http.get("*/api/v1/public/links/tok-1/preview", () =>
    HttpResponse.json({ url: "https://storage.example/ridge", expires_at: FILE.expires_at }),
  ),
  http.post("*/api/v1/public/links/tok-1/report", async ({ request }) => {
    reported.push(await request.json());
    return new HttpResponse(null, { status: 204 });
  }),
);
server.events.on("request:start", ({ request }) => {
  requests.push(request);
});
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
});
afterAll(() => {
  server.close();
});

const auth = createMockAuthAdapter(sessionStorage);
const getSession = vi.spyOn(auth, "getSession");
beforeEach(() => {
  window.scrollTo = vi.fn();
  file = FILE;
  requests = [];
  reported = [];
  sessionStorage.clear();
  localStorage.clear();
  getSession.mockClear();
  setAuthAdapter(auth);
});
afterEach(() => {
  server.resetHandlers();
  window.history.pushState({}, "", "/");
});

function open() {
  window.history.pushState({}, "", "/s/tok-1");
  render(<App />);
  return userEvent.setup();
}

describe("a shared file", () => {
  it("shows what it is and the picture, without asking who is there", async () => {
    open();
    expect(await screen.findByRole("heading", { name: "ridge.jpg" })).toBeInTheDocument();
    expect(screen.getByText(/Image, 3\.0 MB/)).toHaveTextContent("Dec 30, 2026");
    expect(await screen.findByRole("img", { name: "ridge.jpg" })).toHaveAttribute(
      "src",
      "https://storage.example/ridge",
    );
    expect(window.location.pathname).toBe("/s/tok-1");
    expect(getSession).not.toHaveBeenCalled();
    expect(requests.map((request) => request.headers.get("Authorization"))).toEqual([null, null]);
  });

  it("looks the same for someone who is signed in, and does not use their session", async () => {
    await auth.signIn("ann@example.com", "password-1");
    getSession.mockClear();
    open();
    expect(await screen.findByRole("heading", { name: "ridge.jpg" })).toBeInTheDocument();
    expect(screen.queryByText("ann@example.com")).not.toBeInTheDocument();
    expect(getSession).not.toHaveBeenCalled();
  });

  it("is kept out of search engines and sends no referrer", async () => {
    open();
    await screen.findByRole("heading", { name: "ridge.jpg" });
    const meta = (name: string) =>
      document.querySelector(`meta[name="${name}"]`)?.getAttribute("content");
    expect(meta("robots")).toContain("noindex");
    expect(meta("referrer")).toBe("no-referrer");
  });

  it("asks for no picture when the file is not one", async () => {
    file = { ...FILE, name: "contract.pdf", content_type: "application/pdf" };
    open();
    await screen.findByRole("heading", { name: "contract.pdf" });
    expect(requests).toHaveLength(1);
  });

  it("says that a link does not work, once and for every reason", async () => {
    server.use(http.get("*/api/v1/public/links/tok-1", () => problem(404, "Not found.")));
    open();
    expect(
      await screen.findByRole("heading", { name: "This link no longer works" }),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("public-download")).not.toBeInTheDocument();
  });

  it("offers to try again when the server fails", async () => {
    server.use(
      http.get("*/api/v1/public/links/tok-1", () => problem(429, "Wait a little."), { once: true }),
    );
    const user = open();
    expect(await screen.findByRole("alert")).toHaveTextContent("Wait a little.");
    await user.click(screen.getByTestId("public-retry"));
    expect(await screen.findByRole("heading", { name: "ridge.jpg" })).toBeInTheDocument();
  });

  it("says why a download did not start", async () => {
    server.use(
      http.post("*/api/v1/public/links/tok-1/download", () =>
        problem(429, "This file was downloaded too many times."),
      ),
    );
    const user = open();
    await user.click(await screen.findByTestId("public-download"));
    expect(await screen.findByRole("alert")).toHaveTextContent("too many times");
  });

  it("takes a report with a reason and confirms it", async () => {
    const user = open();
    await user.click(await screen.findByTestId("public-report"));
    const dialog = within(screen.getByRole("dialog"));
    await user.click(dialog.getByTestId("report-send"));
    expect(reported).toEqual([]);

    await user.click(dialog.getByRole("radio", { name: /malware/ }));
    await user.click(dialog.getByTestId("report-send"));
    expect(await screen.findByRole("heading", { name: "Thank you" })).toBeInTheDocument();
    expect(reported).toEqual([{ reason: "malware" }]);
    await waitFor(() => {
      expect(dialog.getByTestId("report-close")).toHaveFocus();
    });
  });
});
