import { cleanup, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import { ANN, fakeServer, getFiles, getMe } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// QA acceptance tests for DRO-97 (ADR-010): the signed-in shell, through the whole app.

const EMAIL = ANN;
fakeServer(getMe(), ...getFiles(() => []));
startSignedIn();

async function openSignedIn() {
  openApp();
  await screen.findByRole("heading", { level: 1, name: "Files" });
}

describe("signed-in shell", () => {
  beforeEach(() => {
    document.documentElement.classList.remove("dark");
  });
  afterEach(() => {
    document.documentElement.classList.remove("dark");
  });

  it("has the logo, Files as the current page, the theme and the account", async () => {
    await openSignedIn();

    const header = screen.getByRole("banner");
    expect(within(header).getByRole("link", { name: "Komora" })).toHaveAttribute("href", "/");
    const library = within(header).getByRole("navigation", { name: "Library" });
    expect(within(library).getByRole("link", { name: "Files" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(within(header).getByRole("combobox", { name: "Theme" })).toBeInTheDocument();
    expect(within(header).getByTestId("header-email")).toHaveTextContent(EMAIL);
    expect(within(header).getByRole("button", { name: "Sign out" })).toBe(
      within(header).getByTestId("sign-out-button"),
    );
  });

  it("keeps the chosen theme when the app is opened again", async () => {
    await openSignedIn();
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Theme" }), "Dark theme");
    expect(document.documentElement).toHaveClass("dark");

    cleanup();
    document.documentElement.classList.remove("dark");
    await openSignedIn();

    expect(screen.getByRole("combobox", { name: "Theme" })).toHaveValue("dark");
    expect(document.documentElement).toHaveClass("dark");
  });

  it("goes away on sign-out", async () => {
    await openSignedIn();
    await userEvent.click(screen.getByRole("button", { name: "Sign out" }));

    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByRole("banner")).not.toBeInTheDocument();
  });
});
