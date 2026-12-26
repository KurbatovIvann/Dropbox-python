import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { NoticeProvider, useNotify, type NoticeContent, type ReplaceNotice } from "./Notice";

// DRO-155: notices that arrive close together.

function openNotices() {
  let notify!: ReturnType<typeof useNotify>;
  function Page() {
    notify = useNotify();
    return null;
  }
  render(
    <NoticeProvider>
      <Page />
    </NoticeProvider>,
  );
  return (notice: NoticeContent) => {
    let replace!: ReplaceNotice;
    act(() => {
      replace = notify(notice);
    });
    return (next: NoticeContent) => {
      act(() => {
        replace(next);
      });
    };
  };
}

/** The texts on the screen, from top to bottom. */
const shown = () =>
  screen.queryAllByTestId("notice").map((notice) => notice.querySelector("p")?.textContent);

const undoable = (text: string): NoticeContent => ({
  text,
  action: { label: "Undo", run: () => Promise.resolve() },
});
const failed = (text: string): NoticeContent => ({ text, isError: true });
const busy = (text: string): NoticeContent => ({ text, isBusy: true });

describe("notices", () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it("keeps an action and an error when another notice arrives, the newest last", () => {
    const notify = openNotices();
    notify(undoable("a is in trash"));
    notify(failed("Could not move b"));
    notify({ text: "c is back" });

    expect(shown()).toEqual(["a is in trash", "Could not move b", "c is back"]);
    expect(screen.getByRole("button", { name: "Undo" })).toBeVisible();
  });

  it("replaces a plain notice", () => {
    const notify = openNotices();
    notify({ text: "a is back" });
    notify({ text: "b is back" });
    expect(shown()).toEqual(["b is back"]);

    notify(undoable("c is in trash"));
    expect(shown()).toEqual(["c is in trash"]);
  });

  it("puts a result in place of its own busy notice only", () => {
    const notify = openNotices();
    const replaceA = notify(busy("Moving a"));
    const replaceB = notify(busy("Moving b"));
    expect(shown()).toEqual(["Moving a", "Moving b"]);

    replaceA(undoable("a is in trash"));
    expect(shown()).toEqual(["Moving b", "a is in trash"]);
    replaceB(failed("Could not move b"));
    expect(shown()).toEqual(["a is in trash", "Could not move b"]);
    // The result of "Undo" takes the place of the notice that offered it.
    replaceA({ text: "a is back" });
    expect(shown()).toEqual(["Could not move b", "a is back"]);
  });

  it("shows a result whose busy notice was closed", async () => {
    const notify = openNotices();
    const replace = notify(busy("Moving a"));
    await userEvent.click(screen.getByRole("button", { name: "Close message" }));
    expect(shown()).toEqual([]);

    replace(failed("Could not move a"));
    expect(shown()).toEqual(["Could not move a"]);
  });

  it("shows three at most, and the oldest goes first", () => {
    const notify = openNotices();
    for (const name of ["a", "b", "c", "d"]) notify(failed(name));
    expect(shown()).toEqual(["b", "c", "d"]);
  });

  it("leaves the others when one is closed", async () => {
    const notify = openNotices();
    for (const name of ["a", "b", "c"]) notify(failed(name));
    const [, second] = screen.getAllByTestId("notice");
    if (!second) throw new Error("No second notice");
    await userEvent.click(within(second).getByRole("button", { name: "Close message" }));
    expect(shown()).toEqual(["a", "c"]);
  });

  it("gives each notice its own time", () => {
    vi.useFakeTimers();
    const notify = openNotices();
    const pass = (ms: number) => {
      act(() => {
        vi.advanceTimersByTime(ms);
      });
    };
    notify(undoable("a"));
    pass(6_000);
    notify(undoable("b"));
    notify(failed("c"));
    pass(4_000);
    expect(shown()).toEqual(["b", "c"]);
    pass(6_000);
    expect(shown()).toEqual(["c"]);
  });

  it("announces each new notice without repeating the older ones", () => {
    const notify = openNotices();
    const region = screen.getByRole("status");
    expect(region).toHaveAttribute("aria-atomic", "false");

    notify(failed("a"));
    const [first] = within(region).getAllByTestId("notice");
    notify(failed("b"));
    // The older one is the same element: nothing about it changed.
    expect(within(region).getAllByTestId("notice")[0]).toBe(first);
    expect(within(region).getAllByTestId("notice")).toHaveLength(2);
  });
});
