import { ThemeIcon } from "@/components/icons";
import { isTheme, THEMES, useTheme, type Theme } from "@/lib/theme";

const LABELS: Record<Theme, string> = {
  system: "System theme",
  light: "Light theme",
  dark: "Dark theme",
};

/** A native select, so it opens the platform's own picker on a phone. There, only the icon shows. */
export function ThemeSelect() {
  const [theme, setTheme] = useTheme();
  return (
    <label className="relative flex h-11 items-center rounded-lg text-sm font-medium transition-colors focus-within:ring-[3px] focus-within:ring-ring hover:bg-accent max-md:w-11 max-md:justify-center">
      <ThemeIcon className="pointer-events-none md:absolute md:left-3" />
      <span className="sr-only">Theme</span>
      <select
        data-testid="theme-select"
        className="h-full w-full cursor-pointer appearance-none rounded-lg bg-transparent outline-none max-md:absolute max-md:inset-0 max-md:opacity-0 md:pr-3 md:pl-11"
        value={theme}
        onChange={(event) => {
          if (isTheme(event.target.value)) setTheme(event.target.value);
        }}
      >
        {THEMES.map((option) => (
          <option key={option} value={option} className="bg-card text-card-foreground">
            {LABELS[option]}
          </option>
        ))}
      </select>
    </label>
  );
}
