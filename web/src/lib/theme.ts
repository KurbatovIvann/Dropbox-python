import { useEffect, useState } from "react";

export const THEMES = ["system", "light", "dark"] as const;
export type Theme = (typeof THEMES)[number];

/** Also read by the inline script in index.html, which sets the class before the first paint. */
const STORAGE_KEY = "komora-theme";
const DARK_QUERY = "(prefers-color-scheme: dark)";

export function isTheme(value: string | null): value is Theme {
  return THEMES.some((theme) => theme === value);
}

function readTheme(): Theme {
  try {
    const stored = localStorage.getItem(STORAGE_KEY);
    return isTheme(stored) ? stored : "system";
  } catch {
    // Storage is blocked: the choice lasts until the reload.
    return "system";
  }
}

function saveTheme(theme: Theme): void {
  try {
    localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // As above.
  }
}

/** The chosen theme, kept in this browser. "system" follows the device while the app is open. */
export function useTheme(): [Theme, (theme: Theme) => void] {
  const [theme, setTheme] = useState(readTheme);

  useEffect(() => {
    const system = window.matchMedia(DARK_QUERY);
    const apply = () => {
      const dark = theme === "dark" || (theme === "system" && system.matches);
      document.documentElement.classList.toggle("dark", dark);
    };
    apply();
    system.addEventListener("change", apply);
    return () => {
      system.removeEventListener("change", apply);
    };
  }, [theme]);

  return [
    theme,
    (next) => {
      saveTheme(next);
      setTheme(next);
    },
  ];
}
