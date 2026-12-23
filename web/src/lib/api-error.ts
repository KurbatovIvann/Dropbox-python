import { ApiError } from "@/lib/api";

/** What to tell a person about a failed action. */
export function reasonOf(error: unknown): string {
  return error instanceof ApiError ? error.message : "Could not reach the server. Try again.";
}
