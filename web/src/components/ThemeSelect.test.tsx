import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ThemeSelect } from "./ThemeSelect";

const root = document.documentElement;

/** A system theme the test can switch while the app is open. */
function stubSystem(dark: boolean) {
  const query = Object.assign(new EventTarget(), { matches: dark });
  vi.spyOn(window, "matchMedia").mockReturnValue(query as unknown as MediaQueryList);
  return (next: boolean) => {
    query.matches = next;
    act(() => {
      query.dispatchEvent(new Event("change"));
    });
  };
}

describe("ThemeSelect", () => {
  beforeEach(() => {
    localStorage.clear();
    root.classList.remove("dark");
  });
  afterEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
    root.classList.remove("dark");
  });

  it("follows the system until the person chooses", () => {
    const setSystemDark = stubSystem(true);
    render(<ThemeSelect />);

    expect(screen.getByLabelText("Theme")).toHaveValue("system");
    expect(root).toHaveClass("dark");
    setSystemDark(false);
    expect(root).not.toHaveClass("dark");
  });

  it("keeps the chosen theme after a reload, whatever the system does", async () => {
    const setSystemDark = stubSystem(false);
    const { unmount } = render(<ThemeSelect />);
    await userEvent.selectOptions(screen.getByLabelText("Theme"), "Dark theme");
    expect(root).toHaveClass("dark");

    unmount();
    root.classList.remove("dark");
    render(<ThemeSelect />);

    expect(screen.getByLabelText("Theme")).toHaveValue("dark");
    expect(root).toHaveClass("dark");
    setSystemDark(false);
    expect(root).toHaveClass("dark");
  });

  it("ignores a stored value it does not know", () => {
    stubSystem(false);
    localStorage.setItem("komora-theme", "sepia");
    render(<ThemeSelect />);

    expect(screen.getByLabelText("Theme")).toHaveValue("system");
  });

  it("still switches when the browser blocks storage", async () => {
    stubSystem(false);
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new Error("blocked");
    });
    render(<ThemeSelect />);

    await userEvent.selectOptions(screen.getByLabelText("Theme"), "Dark theme");

    expect(root).toHaveClass("dark");
  });
});
