/// <reference types="vite/client" />

interface ImportMetaEnv {
  /**
   * Neon Auth base URL, e.g. https://ep-xxx.neonauth.<region>.aws.neon.tech/neondb/auth. Without
   * one, `pnpm dev` signs people in by itself (src/lib/auth-mock.ts).
   */
  readonly VITE_NEON_AUTH_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
