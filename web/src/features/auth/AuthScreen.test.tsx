import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AuthScreen } from "./AuthScreen";
import { FormField } from "./FormField";

const root = document.documentElement;

afterEach(() => {
  vi.restoreAllMocks();
  root.classList.remove("dark");
});

describe("AuthScreen", () => {
  it("has one heading and keeps following the system theme", () => {
    const system = Object.assign(new EventTarget(), { matches: false });
    vi.spyOn(window, "matchMedia").mockReturnValue(system as unknown as MediaQueryList);
    render(
      <AuthScreen title="Sign in" description="Welcome back." footer="No account yet?">
        <form />
      </AuthScreen>,
    );
    expect(screen.getByRole("heading")).toHaveTextContent("Sign in");
    expect(root).not.toHaveClass("dark");

    system.matches = true;
    act(() => {
      system.dispatchEvent(new Event("change"));
    });
    expect(root).toHaveClass("dark");
  });
});

describe("FormField", () => {
  it("ties the hint to the field", () => {
    render(
      <FormField id="password" label="Password" type="password" hint="At least 8 characters" />,
    );
    expect(screen.getByLabelText("Password")).toHaveAccessibleDescription("At least 8 characters");
  });
});
