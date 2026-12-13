import { AuthClientError, type AuthAdapter, type AuthSession } from "./auth";

// Dev-only stand-in for Neon Auth, for screenshots and offline work: `VITE_AUTH_MOCK=true pnpm dev`.
// Never bundled in production (see loadDefaultAdapter in ./auth). Rules:
// - any email and password sign in, except the password "wrong-password";
// - sign-up always asks for a code, and the code is 123456;
// - the token is `mock.<email>`; the real API rejects it, so mock the API too (or expect 401s).

export const MOCK_CODE = "123456";
const STORAGE_KEY = "dbx-auth-mock-session";

function sessionFor(email: string): AuthSession {
  return { user: { id: `mock-${email}`, email }, token: `mock.${email}` };
}

export function createMockAuthAdapter(storage: Storage = window.sessionStorage): AuthAdapter {
  const pending = new Set<string>();

  return {
    getSession() {
      const email = storage.getItem(STORAGE_KEY);
      return Promise.resolve(email ? sessionFor(email) : null);
    },
    signIn(email, password) {
      if (password === "wrong-password") {
        return Promise.reject(
          new AuthClientError("invalid_credentials", "Invalid email or password"),
        );
      }
      storage.setItem(STORAGE_KEY, email);
      return Promise.resolve();
    },
    signUp(email) {
      pending.add(email);
      return Promise.resolve({ verificationRequired: true });
    },
    verifyEmail(email, code) {
      if (code !== MOCK_CODE || !pending.has(email)) {
        return Promise.reject(new AuthClientError("invalid_code", "Invalid OTP"));
      }
      pending.delete(email);
      storage.setItem(STORAGE_KEY, email);
      return Promise.resolve();
    },
    signOut() {
      storage.removeItem(STORAGE_KEY);
      return Promise.resolve();
    },
  };
}
