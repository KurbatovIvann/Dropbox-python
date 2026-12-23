import { describe, expect, it } from "vitest";

import { ApiError } from "@/lib/api";
import { AuthClientError } from "@/lib/auth";

import { errorMessage } from "./auth-messages";

describe("errorMessage", () => {
  it("explains auth errors in plain words", () => {
    expect(errorMessage(new AuthClientError("user_exists", "USER_ALREADY_EXISTS"))).toBe(
      "An account with this email already exists. Sign in instead.",
    );
    expect(errorMessage(new AuthClientError("not_configured", "x"))).toBe(
      "Sign-in is not configured for this site.",
    );
  });

  it("uses the API's problem detail, with fallbacks", () => {
    expect(errorMessage(new ApiError(403, "Forbidden", "Verify your email address first."))).toBe(
      "Verify your email address first.",
    );
    expect(errorMessage(new ApiError(403, "Forbidden", null))).toBe(
      "You cannot sign in to this site right now.",
    );
    expect(errorMessage(new ApiError(401, "Unauthorized", null))).toBe(
      "Your session expired. Sign in again.",
    );
    expect(errorMessage(new ApiError(503, "Service Unavailable", null))).toBe(
      "The server could not sign you in. Try again later.",
    );
  });

  it("treats anything else as a network problem", () => {
    expect(errorMessage(new TypeError("Failed to fetch"))).toBe(
      "Could not reach the server. Check your connection and try again.",
    );
  });
});
