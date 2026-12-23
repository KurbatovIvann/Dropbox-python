/**
 * For an action that takes its own row off the page, and the focus with it: go on from the top.
 * Waits for the page to show the new list; does nothing if the focus is still somewhere.
 */
export function focusPageTitle(): void {
  setTimeout(() => {
    if (document.activeElement === document.body) document.querySelector("h1")?.focus();
  });
}
