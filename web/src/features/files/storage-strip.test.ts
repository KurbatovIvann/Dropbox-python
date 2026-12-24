import { describe, expect, it } from "vitest";

import type { FileItem } from "@/lib/api";

import { groupByKind } from "./storage-strip";

function file(name: string, size: number): FileItem {
  return {
    id: name,
    name,
    size,
    content_type: null,
    created_at: "2026-12-20T10:00:00Z",
    parent_id: null,
  };
}

describe("groupByKind", () => {
  it("makes one slice per file, biggest first, in a fixed order of kinds", () => {
    const groups = groupByKind([file("a.zip", 50), file("b.png", 100), file("c.png", 300)]);

    expect(groups).toEqual([
      { kind: "image", count: 2, size: 400, slices: [300, 100] },
      { kind: "archive", count: 1, size: 50, slices: [50] },
    ]);
  });

  it("joins files too small to see into one slice, so no bytes are lost", () => {
    const tiny = Array.from({ length: 500 }, (_, index) => file(`${String(index)}.txt`, 1));
    const groups = groupByKind([file("film.mp4", 100_000), ...tiny]);

    expect(groups[0]).toEqual({ kind: "document", count: 500, size: 500, slices: [500] });
    expect(groups[1]?.slices).toEqual([100_000]);
  });

  it("copes with empty files", () => {
    expect(groupByKind([file("empty.txt", 0)])).toMatchObject([{ kind: "document", size: 0 }]);
    expect(groupByKind([])).toEqual([]);
  });
});
