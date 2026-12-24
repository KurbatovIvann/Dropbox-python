import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http } from "msw/http";
import { beforeEach, describe, expect, it } from "vitest";

import type { FileItem } from "@/lib/api";
import { ANN, ME, apiAnswer, fakeFile, fakeServer, getFiles } from "@/test/api";
import { openApp, startSignedIn } from "@/test/app";

// DRO-110 acceptance: whose space is shown, and what happens after the hourly limit.

const MB = 1024 * 1024;
const BOB = "bob@example.com";

const file = (name: string, size: number): FileItem =>
  fakeFile(name, { size, content_type: "video/mp4", created_at: "2026-12-11T08:30:00Z" });

let email = ANN;
const mine = () => [email === ANN ? file("ann.mp4", 100 * MB) : file("bob.mp4", 7 * MB)];

fakeServer(
  http.get("*/api/v1/me", () =>
    apiAnswer("Me", {
      ...ME,
      id: email,
      email,
      used_bytes: (email === ANN ? 100 : 7) * MB,
    }),
  ),
  ...getFiles(mine),
);
startSignedIn();

beforeEach(() => {
  email = ANN;
});

describe("space", () => {
  it("of one account is never shown to the next one in the same tab", async () => {
    openApp();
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
