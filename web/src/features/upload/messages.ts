import { ApiError } from "@/lib/api";

import { StorageUploadError } from "./storage";

/** A readable reason for a failed upload, for the per-file error line. */
export function uploadErrorMessage(error: unknown): string {
  if (error instanceof StorageUploadError) {
    return error.status === 0
      ? "The upload was interrupted. Check your connection and try again."
      : "Storage rejected the file. Try again.";
  }
  if (error instanceof ApiError) {
    switch (error.status) {
      case 413:
        return "This file is too large. The limit is 100 MB per file.";
      case 507:
        return error.detail ?? "Your storage quota is full.";
      case 409:
        return error.detail ?? "The upload could not be finished. Try again.";
      case 422:
        return error.detail ?? "This file cannot be uploaded.";
      case 503:
        return "File storage is unavailable right now. Try again later.";
      default:
        return error.detail ?? `The upload failed (${error.title}).`;
    }
  }
  return "The upload failed. Check your connection and try again.";
}
