import { useSyncExternalStore } from "react";

// Auth state for the SPA (ADR-006). Features and lib/api.ts talk to Neon Auth only through this
// module, so tests (and the dev mock) can swap the adapter without touching the network.

export interface AuthUser {
  id: string;
  email: string;
}

export interface AuthSession {
  user: AuthUser;
  /** Short-lived JWT for `Authorization: Bearer` on /api/v1. */
  token: string;
}

export type AuthErrorCode =
  | "invalid_credentials"
  | "user_exists"
  | "sign_up_closed"
  | "weak_password"
  | "email_not_verified"
  | "invalid_code"
  | "code_expired"
  | "too_many_attempts"
  | "rate_limited"
  | "not_configured"
  | "unknown";

export class AuthClientError extends Error {
  readonly code: AuthErrorCode;

  constructor(code: AuthErrorCode, message: string) {
    super(message);
    this.name = "AuthClientError";
    this.code = code;
  }
}

export interface AuthAdapter {
  /** The current session, or null when signed out. `forceRefresh` skips any cached JWT. */
  getSession(options?: { forceRefresh?: boolean }): Promise<AuthSession | null>;
  signIn(email: string, password: string): Promise<void>;
  /** Creates the account; resolves `verificationRequired` when an email code must be entered. */
  signUp(email: string, password: string): Promise<{ verificationRequired: boolean }>;
  /** Checks the email code. Neon Auth usually signs the user in; callers check the session. */
  verifyEmail(email: string, code: string): Promise<void>;
  /** Emails a new verification code, replacing the old one (e.g. expired or used up). */
  sendVerificationCode(email: string): Promise<void>;
  signOut(): Promise<void>;
}

export type AuthState =
  { status: "loading" } | { status: "signed-out" } | { status: "signed-in"; user: AuthUser };

let adapterPromise: Promise<AuthAdapter> | null = null;
let state: AuthState = { status: "loading" };
let refreshInFlight: Promise<string | null> | null = null;
const listeners = new Set<() => void>();

function loadDefaultAdapter(): Promise<AuthAdapter> {
  // The mock is dev-only: `import.meta.env.DEV` is false in production builds, so the branch and
  // its chunk are dropped from dist/.
  if (import.meta.env.DEV && import.meta.env.VITE_AUTH_MOCK === "true") {
    return import("./auth-mock").then((m) => m.createMockAuthAdapter());
  }
  const baseUrl = import.meta.env.VITE_NEON_AUTH_URL ?? "";
  return import("./neon-auth").then((m) => m.createNeonAuthAdapter(baseUrl));
}

function adapter(): Promise<AuthAdapter> {
  adapterPromise ??= loadDefaultAdapter();
  return adapterPromise;
}

function setState(next: AuthState): void {
  state = next;
  for (const listener of listeners) listener();
}

/** Replace the adapter and reset the state. For tests and the dev mock only. */
export function setAuthAdapter(next: AuthAdapter): void {
  adapterPromise = Promise.resolve(next);
  refreshInFlight = null;
  setState({ status: "loading" });
}

export function getAuthState(): AuthState {
  return state;
}

export function subscribeAuth(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useAuthState(): AuthState {
  return useSyncExternalStore(subscribeAuth, getAuthState);
}

/** Throws if Neon Auth does not answer. Only its answer can say that the session is over. */
async function readSession(forceRefresh: boolean): Promise<AuthSession | null> {
  const session = await (await adapter()).getSession({ forceRefresh });
  setState(session ? { status: "signed-in", user: session.user } : { status: "signed-out" });
  return session;
}

/** The signed-in user, loading the session once on first use. Used by the route guard. */
export async function ensureSession(): Promise<AuthUser | null> {
  if (state.status === "loading") {
    try {
      await readSession(false);
    } catch {
      // Nobody is known to be signed in yet, and the sign-in page is the place to try again.
      setState({ status: "signed-out" });
    }
  }
  return state.status === "signed-in" ? state.user : null;
}

/** Reload the session from Neon Auth, e.g. after sign-in. */
export async function refreshSession(): Promise<AuthUser | null> {
  return (await readSession(false))?.user ?? null;
}

/**
 * The JWT for the API, or null without a session. `forceRefresh` asks Neon Auth for a new one (once
 * at a time). Throws if Neon Auth does not answer.
 */
export async function getAccessToken(
  options: { forceRefresh?: boolean } = {},
): Promise<string | null> {
  if (!options.forceRefresh) return (await (await adapter()).getSession())?.token ?? null;
  refreshInFlight ??= readSession(true)
    .then((session) => session?.token ?? null)
    .finally(() => {
      refreshInFlight = null;
    });
  return refreshInFlight;
}

export async function signIn(email: string, password: string): Promise<void> {
  await (await adapter()).signIn(email, password);
}

export async function signUp(
  email: string,
  password: string,
): Promise<{ verificationRequired: boolean }> {
  return (await adapter()).signUp(email, password);
}

export async function verifyEmail(email: string, code: string): Promise<void> {
  await (await adapter()).verifyEmail(email, code);
}

export async function sendVerificationCode(email: string): Promise<void> {
  await (await adapter()).sendVerificationCode(email);
}

/** Ends the session. Never throws: the local state is signed out even if the server call fails. */
export async function signOut(): Promise<void> {
  try {
    await (await adapter()).signOut();
  } catch {
    // The session cookie may already be gone; the SPA is signed out either way.
  }
  setState({ status: "signed-out" });
}
