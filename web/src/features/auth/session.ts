import { apiSend } from "@/lib/api";
import { refreshSession, signOut, type AuthUser } from "@/lib/auth";

/**
 * After Neon Auth accepted the credentials, ask the API who we are. If it refuses
 * (too many new accounts today, say), we sign out again and the caller shows the error.
 */
export async function finishSignIn(): Promise<AuthUser> {
  try {
    await apiSend("/me");
  } catch (error) {
    await signOut();
    throw error;
  }
  const user = await refreshSession();
  if (!user) throw new Error("No session after sign-in");
  return user;
}
