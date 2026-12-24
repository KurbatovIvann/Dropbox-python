import { createAuthClient } from "better-auth/client";
import { emailOTPClient } from "better-auth/client/plugins";

import { AuthClientError, type AuthAdapter, type AuthErrorCode, type AuthSession } from "./auth";

// Neon Auth is managed Better Auth (ADR-006). The session lives in an httpOnly cookie on the auth
// domain; `GET /get-session` returns the short-lived JWT for our API in the `set-auth-jwt` header
// (https://neon.com/docs/auth/guides/plugins/jwt). We cache that JWT until shortly before `exp`.

const JWT_HEADER = "set-auth-jwt";
/** Ask for a new JWT this long before the cached one expires. */
const EXPIRY_MARGIN_MS = 30_000;

interface BetterAuthError {
  code?: string | undefined;
  message?: string | undefined;
  status: number;
}

export function jwtExpiresAt(jwt: string): number | null {
  try {
    const payload = jwt.split(".")[1] ?? "";
    const json = atob(payload.replace(/-/g, "+").replace(/_/g, "/"));
    const exp = (JSON.parse(json) as { exp?: unknown }).exp;
    return typeof exp === "number" ? exp * 1000 : null;
  } catch {
    return null;
  }
}

export function toAuthError(error: BetterAuthError): AuthClientError {
  const code = (error.code ?? "").toUpperCase();
  const byCode: Record<string, AuthErrorCode> = {
    INVALID_EMAIL_OR_PASSWORD: "invalid_credentials",
    INVALID_EMAIL: "invalid_credentials",
    USER_ALREADY_EXISTS: "user_exists",
    USER_ALREADY_EXISTS_USE_ANOTHER_EMAIL: "user_exists",
    EMAIL_PASSWORD_SIGN_UP_DISABLED: "sign_up_closed",
    PASSWORD_TOO_SHORT: "weak_password",
    PASSWORD_TOO_LONG: "weak_password",
    EMAIL_NOT_VERIFIED: "email_not_verified",
    INVALID_OTP: "invalid_code",
    OTP_EXPIRED: "code_expired",
    TOO_MANY_ATTEMPTS: "too_many_attempts",
  };
  const mapped = byCode[code] ?? (error.status === 429 ? "rate_limited" : "unknown");
  return new AuthClientError(
    mapped,
    error.message ?? `Auth request failed (${String(error.status)})`,
  );
}

function notConfigured(): AuthAdapter {
  const fail = () =>
    Promise.reject(new AuthClientError("not_configured", "VITE_NEON_AUTH_URL is not set"));
  return {
    getSession: () => Promise.resolve(null),
    signIn: fail,
    signUp: fail,
    verifyEmail: fail,
    sendVerificationCode: fail,
    signOut: () => Promise.resolve(),
  };
}

export function createNeonAuthAdapter(baseUrl: string): AuthAdapter {
  if (!baseUrl) return notConfigured();

  const client = createAuthClient({ baseURL: baseUrl, plugins: [emailOTPClient()] });
  let cached: AuthSession | null = null;

  async function fetchSession(): Promise<AuthSession | null> {
    const captured: { jwt: string | null } = { jwt: null };
    const { data, error } = await client.getSession({
      fetchOptions: {
        onSuccess: (ctx) => {
          captured.jwt = ctx.response.headers.get(JWT_HEADER);
        },
      },
    });
    // The session was refused, which is an answer. Any other error is not: the session may be fine.
    if (error?.status === 401) return null;
    if (error) throw toAuthError(error);
    if (!data || !captured.jwt) return null;
    return { user: { id: data.user.id, email: data.user.email }, token: captured.jwt };
  }

  return {
    async getSession(options = {}) {
      const exp = cached ? jwtExpiresAt(cached.token) : null;
      const fresh = exp !== null && exp - EXPIRY_MARGIN_MS > Date.now();
      if (!options.forceRefresh && cached && fresh) return cached;
      cached = await fetchSession();
      return cached;
    },

    async signIn(email, password) {
      cached = null;
      const { error } = await client.signIn.email({ email, password });
      if (error) throw toAuthError(error);
    },

    async signUp(email, password) {
      cached = null;
      const name = email.split("@")[0] ?? email;
      const { data, error } = await client.signUp.email({ email, password, name });
      if (error) throw toAuthError(error);
      // With email verification on, sign-up creates the user but no session.
      return { verificationRequired: !data.token };
    },

    async verifyEmail(email, code) {
      cached = null;
      const { error } = await client.emailOtp.verifyEmail({ email, otp: code });
      if (error) throw toAuthError(error);
    },

    async sendVerificationCode(email) {
      const { error } = await client.emailOtp.sendVerificationOtp({
        email,
        type: "email-verification",
      });
      if (error) throw toAuthError(error);
    },

    async signOut() {
      cached = null;
      await client.signOut();
    },
  };
}
