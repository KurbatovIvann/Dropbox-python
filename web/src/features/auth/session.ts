import { apiJson } from "@/lib/api";
import { refreshSession, signOut, type AuthUser } from "@/lib/auth";

/**
 * After Neon Auth accepted the credentials, ask the API who we are. The API answers 403 for an
 * email that is not invited or not verified; then we sign out again and the caller shows the error.
 */
export async function finishSignIn(): Promise<AuthUser> {
  try {
    await apiJson<{ id: string; email: string }>("/me");
  } catch (error) {
    await signOut();
    throw error;
  }
  const user = await refreshSession();
  if (!user) throw new Error("No session after sign-in");
  return user;
}
