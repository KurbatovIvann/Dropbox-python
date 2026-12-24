import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api";

import { uploadErrorMessage } from "./messages";
import { StorageUploadError } from "./storage";

describe("uploadErrorMessage", () => {
  it.each([
    [
      new ApiError(413, "Content Too Large", "A file can be at most 104857600 bytes."),
      /too large.*100 MB/,
    ],
    [new ApiError(507, "Insufficient Storage", "Your storage quota is full."), /quota is full/],
    [new ApiError(507, "Insufficient Storage", null), /quota is full/],
    [new ApiError(409, "Upload expired", "The upload link expired."), /link expired/],
    [new ApiError(409, "Conflict", null), /could not be finished/],
    [new ApiError(422, "Unprocessable", "A file name cannot contain '/'."), /cannot contain/],
    [new ApiError(503, "Service Unavailable", null), /unavailable/],
    [new ApiError(500, "Internal Server Error", null), /Internal Server Error/],
    [new StorageUploadError(0), /interrupted/],
    [new StorageUploadError(403), /Storage rejected/],
    [new Error("boom"), /upload failed/],
  ])("explains %o", (error, text) => {
    expect(uploadErrorMessage(error)).toMatch(text);
  });
});
