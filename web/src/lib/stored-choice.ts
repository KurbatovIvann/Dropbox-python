/** Small per-browser preferences. A browser that blocks storage keeps them until the reload. */
export function readChoice<T extends string>(key: string, options: readonly T[], fallback: T): T {
  try {
    const stored = localStorage.getItem(key);
    return options.find((option) => option === stored) ?? fallback;
  } catch {
    return fallback;
  }
}

export function saveChoice(key: string, choice: string): void {
  try {
    localStorage.setItem(key, choice);
  } catch {
    // Blocked: nothing to do, the choice still applies until the reload.
  }
}
