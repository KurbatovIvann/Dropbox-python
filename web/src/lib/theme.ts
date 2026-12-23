import { useEffect, useState } from "react";

import { readChoice, saveChoice } from "./stored-choice";

export const THEMES = ["system", "light", "dark"] as const;
export type Theme = (typeof THEMES)[number];

/** Also read by the inline script in index.html, which sets the class before the first paint. */
const STORAGE_KEY = "komora-theme";
const DARK_QUERY = "(prefers-color-scheme: dark)";

export function isTheme(value: string): value is Theme {
  return THEMES.some((theme) => theme === value);
}

/** The chosen theme, kept in this browser. "system" follows the device while the app is open. */
export function useTheme(): [Theme, (theme: Theme) => void] {
  const [theme, setTheme] = useState(() => readChoice(STORAGE_KEY, THEMES, "system"));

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
      saveChoice(STORAGE_KEY, next);
      setTheme(next);
    },
  ];
}
