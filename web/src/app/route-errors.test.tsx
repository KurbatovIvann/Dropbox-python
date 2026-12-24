import { screen } from "@testing-library/react";
import { http } from "msw/http";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Schemas } from "@/lib/api";
import { apiAnswer, fakeServer, getFiles, getMe } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

let links: Schemas["LinkOut"][] = [];
fakeServer(
  getMe(),
  ...getFiles(() => []),
  http.get("*/api/v1/links", () => apiAnswer("LinkList", { items: links })),
);
startSignedIn();

afterEach(() => {
  vi.restoreAllMocks();
});

describe("a page that cannot be shown", () => {
  it("says so inside the app, and works again once what broke it is gone", async () => {
    // React reports the error that the page below throws on purpose.
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    vi.spyOn(console, "warn").mockImplementation(() => undefined);
    links = [null as never];
    const user = openApp("/links");

    await screen.findByRole("heading", { level: 1, name: "Something went wrong" });
    expect(screen.getByRole("navigation", { name: "Library" })).toBeInTheDocument();

    links = [];
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("heading", { name: "No shared links" })).toBeInTheDocument();
  });
});

describe("an address without a page", () => {
  it("says so and leads to Files", async () => {
    const user = openApp("/no-such-page");

    await screen.findByRole("heading", { level: 1, name: "Page not found" });
    await user.click(screen.getByRole("link", { name: "Go to Files" }));
    expect(await screen.findByRole("heading", { level: 1, name: "Files" })).toBeInTheDocument();
  });
});
