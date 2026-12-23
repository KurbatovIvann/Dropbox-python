import { describe, expect, it } from "vitest";

import { formatDay, formatSize, formatUploadedAt } from "./format";

describe("formatSize", () => {
  it.each([
    [0, "0 B"],
    [1023, "1023 B"],
    [1024, "1.0 KB"],
    [1536, "1.5 KB"],
    [845_312, "826 KB"],
    [2_457_600, "2.3 MB"],
    [100 * 1024 * 1024, "100 MB"],
    [3 * 1024 ** 3, "3.0 GB"],
  ])("formats %i bytes as %s", (bytes, text) => {
    expect(formatSize(bytes)).toBe(text);
  });
});

describe("formatUploadedAt", () => {
  it("formats an ISO timestamp as a date with a time", () => {
    expect(formatUploadedAt("2026-12-13T10:15:00Z")).toMatch(/2026/);
  });

  it("returns the input when it is not a date", () => {
    expect(formatUploadedAt("not a date")).toBe("not a date");
  });
});

describe("formatDay", () => {
  // Local times, so the test does not depend on the machine's time zone.
  const now = new Date(2027, 0, 1, 0, 30);

  it.each([
    [new Date(2027, 0, 1, 0, 5), "Today"],
    [new Date(2026, 11, 31, 23, 59), "Yesterday"],
    [new Date(2026, 11, 31, 0, 0), "Yesterday"],
  ])("%s is %s", (date, day) => {
    expect(formatDay(date.toISOString(), now)).toBe(day);
  });

  it("names an older day in full", () => {
    expect(formatDay(new Date(2026, 11, 30, 12).toISOString(), now)).toMatch(/30.*2026/);
  });

  it("returns the input when it is not a date", () => {
    expect(formatDay("not a date", now)).toBe("not a date");
  });
});
