import { ApiError } from "@/lib/api";
import { AuthClientError } from "@/lib/auth";

const AUTH_MESSAGES: Record<AuthClientError["code"], string> = {
  invalid_credentials: "Wrong email or password.",
  user_exists: "An account with this email already exists. Sign in instead.",
  sign_up_closed: "Sign-up is closed right now. If you have an account, you can still sign in.",
  weak_password: "Use a password of at least 8 characters.",
  email_not_verified: "Verify your email first: use the code we sent you.",
  invalid_code: "That code is wrong or expired. Check the latest email, or send a new code.",
  code_expired: "That code has expired. Send a new code and enter it here.",
  too_many_attempts: "Too many wrong codes, so this one no longer works. Send a new code.",
  rate_limited: "Too many attempts. Wait a minute and try again.",
  not_configured: "Sign-in is not configured for this site.",
  unknown: "Something went wrong. Try again.",
};

/** A sentence for the inline error under a form. Never throws. */
export function errorMessage(error: unknown): string {
  if (error instanceof AuthClientError) return AUTH_MESSAGES[error.code];
  if (error instanceof ApiError) {
    if (error.status === 403) return error.detail ?? "You cannot sign in to this site right now.";
    if (error.status === 401) return "Your session expired. Sign in again.";
    return error.detail ?? "The server could not sign you in. Try again later.";
  }
  return "Could not reach the server. Check your connection and try again.";
}
