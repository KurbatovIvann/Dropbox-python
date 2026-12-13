import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { HomePage } from "./HomePage";

describe("HomePage", () => {
  it("renders the heading", () => {
    render(<HomePage />);
    expect(screen.getByRole("heading", { level: 1, name: "Dropbox-python" })).toBeInTheDocument();
  });

  it("counts clicks on the hello button", async () => {
    const user = userEvent.setup();
    render(<HomePage />);
    const button = screen.getByTestId("home-hello-button");

    await user.click(button);
    await user.click(button);

    expect(button).toHaveTextContent("Hello × 2");
  });
});
