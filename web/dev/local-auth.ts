import { generateKeyPairSync, randomUUID, sign } from "node:crypto";
import type { Plugin } from "vite";

/**
 * The server half of local sign-in: gives out tokens that the local API accepts, and the key to
 * check them with. `src/lib/auth-mock.ts` is the browser half.
 *
 * The key is made when the dev server starts and is never written down. The API trusts it only
 * where DBX_AUTH_JWKS_URL points here, as `.env.example` does.
 */
export function localAuth(): Plugin {
  const { publicKey, privateKey } = generateKeyPairSync("ed25519");
  const kid = randomUUID();

  function tokenFor(email: string, origin: string): string {
    const now = Math.floor(Date.now() / 1000);
    const parts = [
      { alg: "EdDSA", kid },
      {
        sub: `local-${email}`,
        email,
        emailVerified: true,
        iss: origin,
        aud: origin,
        iat: now,
        exp: now + 15 * 60,
      },
    ].map((part) => Buffer.from(JSON.stringify(part)).toString("base64url"));
    const signature = sign(null, Buffer.from(parts.join(".")), privateKey);
    return [...parts, signature.toString("base64url")].join(".");
  }

  return {
    name: "komora-local-auth",
    apply: "serve",
    configureServer(server) {
      const origin = `http://localhost:${String(server.config.server.port)}`;
      server.middlewares.use("/__dev/jwks.json", (_request, response) => {
        response.setHeader("Content-Type", "application/json");
        response.end(JSON.stringify({ keys: [{ ...publicKey.export({ format: "jwk" }), kid }] }));
      });
      server.middlewares.use("/__dev/token", (request, response) => {
        const email = new URL(request.url ?? "", origin).searchParams.get("email") ?? "";
        response.end(tokenFor(email, origin));
      });
    },
  };
}
