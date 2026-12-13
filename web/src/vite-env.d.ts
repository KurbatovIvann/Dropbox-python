/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Neon Auth base URL, e.g. https://ep-xxx.neonauth.<region>.aws.neon.tech/neondb/auth */
  readonly VITE_NEON_AUTH_URL?: string;
  /** "true" swaps Neon Auth for the dev-only mock (ignored in production builds). */
  readonly VITE_AUTH_MOCK?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
