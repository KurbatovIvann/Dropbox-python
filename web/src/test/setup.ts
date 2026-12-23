import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(() => {
  cleanup();
});

// jsdom has no matchMedia: a light, never-changing system. Tests that need more replace it.
Object.defineProperty(window, "matchMedia", {
  writable: true,
  value: (query: string) =>
    Object.assign(new EventTarget(), { matches: false, media: query }) as MediaQueryList,
});

// jsdom has no modal dialogs: opening one only makes it visible.
HTMLDialogElement.prototype.showModal = function () {
  this.open = true;
};
HTMLDialogElement.prototype.close = function () {
  this.open = false;
  this.dispatchEvent(new Event("close"));
};
