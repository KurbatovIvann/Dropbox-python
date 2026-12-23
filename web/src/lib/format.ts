const UNITS = ["B", "KB", "MB", "GB", "TB"] as const;

/** 1536 → "1.5 KB". Binary multiples, the way file managers usually show sizes. */
export function formatSize(bytes: number): string {
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const digits = unit === 0 || value >= 10 ? 0 : 1;
  return `${value.toFixed(digits)} ${UNITS[unit] ?? "B"}`;
}

/** "1 file", "5 files" */
export function formatFileCount(count: number): string {
  return `${String(count)} ${count === 1 ? "file" : "files"}`;
}

const dateFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

/** An ISO timestamp in the user's locale and time zone, e.g. "Dec 13, 2026, 10:15 AM". */
export function formatUploadedAt(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : dateFormat.format(date);
}

const dateOnlyFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });

/** The same without the time: "Dec 13, 2026". */
export function formatDate(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : dateOnlyFormat.format(date);
}

const DAY_MS = 24 * 60 * 60 * 1000;

/** From now until an ISO timestamp, in started days: "29 days", "1 day". */
export function formatTimeLeft(iso: string, now = Date.now()): string {
  const days = Math.max(1, Math.ceil((new Date(iso).getTime() - now) / DAY_MS));
  return days === 1 ? "1 day" : `${String(days)} days`;
}

const dayFormat = new Intl.DateTimeFormat(undefined, { dateStyle: "full" });

/** The day of an ISO timestamp in the user's time zone: "Today", "Yesterday" or the full date. */
export function formatDay(iso: string, now = new Date()): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  const yesterday = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
  if (date.toDateString() === now.toDateString()) return "Today";
  if (date.toDateString() === yesterday.toDateString()) return "Yesterday";
  return dayFormat.format(date);
}
