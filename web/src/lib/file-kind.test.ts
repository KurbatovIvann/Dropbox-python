import { describe, expect, it } from "vitest";

import { fileKind } from "./file-kind";

describe("fileKind", () => {
  it.each([
    ["Ridge at dawn.JPG", null, "image"],
    ["Договір оренди.pdf", "application/pdf", "document"],
    ["Budget.xlsx", "application/octet-stream", "sheet"],
    ["export.csv", "text/csv", "sheet"],
    ["walk.mp4", "video/mp4", "video"],
    ["talk.m4a", null, "audio"],
    ["backup.tar.gz", "application/gzip", "archive"],
    ["no-extension", "image/png", "image"],
    ["README", "text/plain", "document"],
    ["firmware.bin", "application/octet-stream", "other"],
    ["unknown", null, "other"],
  ])("puts %s (%s) under %s", (name, type, kind) => {
    expect(fileKind(name, type)).toBe(kind);
  });
});
