import { AuthClientError, type AuthAdapter, type AuthSession } from "./auth";

// Dev-only stand-in for Neon Auth, for screenshots and offline work: `VITE_AUTH_MOCK=true pnpm dev`.
// Never bundled in production (see loadDefaultAdapter in ./auth). Rules:
// - any email and password sign in, except the password "wrong-password";
// - sign-up always asks for a code, and the code is 123456; until it is entered, signing in fails
//   with email_not_verified (the account survives a reload, like a real unverified account);
// - the code 999999 counts as too many attempts and 111111 as expired: both use the code up, so
//   123456 works again only after "send a new code";
// - the token is `mock.<email>`; the real API rejects it, so mock the API too (or expect 401s).

export const MOCK_CODE = "123456";
export const MOCK_CODE_TOO_MANY_ATTEMPTS = "999999";
export const MOCK_CODE_EXPIRED = "111111";
const STORAGE_KEY = "dbx-auth-mock-session";
const UNVERIFIED_KEY = "dbx-auth-mock-unverified";

/** Unverified emails, each with whether its current code can still be used. */
type Unverified = Record<string, "usable" | "spent">;

function sessionFor(email: string): AuthSession {
  return { user: { id: `mock-${email}`, email }, token: `mock.${email}` };
}

export function createMockAuthAdapter(storage: Storage = window.sessionStorage): AuthAdapter {
  function unverified(): Unverified {
    return JSON.parse(storage.getItem(UNVERIFIED_KEY) ?? "{}") as Unverified;
  }

  function saveUnverified(next: Unverified): void {
    if (Object.keys(next).length === 0) storage.removeItem(UNVERIFIED_KEY);
    else storage.setItem(UNVERIFIED_KEY, JSON.stringify(next));
  }

  function spendCode(email: string): void {
    saveUnverified({ ...unverified(), [email]: "spent" });
  }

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
      if (email in unverified()) {
        return Promise.reject(new AuthClientError("email_not_verified", "Email not verified"));
      }
      storage.setItem(STORAGE_KEY, email);
      return Promise.resolve();
    },
    signUp(email) {
      saveUnverified({ ...unverified(), [email]: "usable" });
      return Promise.resolve({ verificationRequired: true });
    },
    verifyEmail(email, code) {
      const state = unverified()[email];
      if (code === MOCK_CODE_TOO_MANY_ATTEMPTS) {
        spendCode(email);
        return Promise.reject(new AuthClientError("too_many_attempts", "Too many attempts"));
      }
      if (code === MOCK_CODE_EXPIRED || (state === "spent" && code === MOCK_CODE)) {
        spendCode(email);
        return Promise.reject(new AuthClientError("code_expired", "OTP expired"));
      }
      if (code !== MOCK_CODE || state !== "usable") {
        return Promise.reject(new AuthClientError("invalid_code", "Invalid OTP"));
      }
      saveUnverified(
        Object.fromEntries(Object.entries(unverified()).filter(([key]) => key !== email)),
      );
      storage.setItem(STORAGE_KEY, email);
      return Promise.resolve();
    },
    sendVerificationCode(email) {
      // Like Neon Auth, never reveal whether the email has an account.
      if (email in unverified()) saveUnverified({ ...unverified(), [email]: "usable" });
      return Promise.resolve();
    },
    signOut() {
      storage.removeItem(STORAGE_KEY);
      return Promise.resolve();
    },
  };
}
