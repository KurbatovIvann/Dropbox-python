import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// Every test starts at `/` with nothing saved in the browser.
afterEach(() => {
  cleanup();
  localStorage.clear();
  sessionStorage.clear();
  window.history.replaceState({}, "", "/");
});

// jsdom has no matchMedia: a light, never-changing system. Tests that need more replace it.
Object.defineProperty(window, "matchMedia", {
  writable: true,
  value: (query: string) =>
    Object.assign(new EventTarget(), { matches: false, media: query }) as MediaQueryList,
});

// jsdom has no modal dialogs. This keeps what our code counts on: the focus goes in and comes back.
const focusedBefore = new WeakMap<HTMLDialogElement, Element | null>();
HTMLDialogElement.prototype.showModal = function () {
  focusedBefore.set(this, document.activeElement);
  this.open = true;
  this.querySelector<HTMLElement>("input, button")?.focus();
};
HTMLDialogElement.prototype.close = function () {
  this.open = false;
  const before = focusedBefore.get(this);
  if (before instanceof HTMLElement) before.focus();
  this.dispatchEvent(new Event("close"));
};

// jsdom lays nothing out, so nothing ever comes into view. Tests that need it replace this.
window.IntersectionObserver = class {
  observe() {
    // Never called back.
  }
  disconnect() {
    // Nothing to release.
  }
} as unknown as typeof IntersectionObserver;

// jsdom has no layout, so nothing to scroll.
window.scrollTo = () => undefined;
Element.prototype.scrollIntoView = () => undefined;
