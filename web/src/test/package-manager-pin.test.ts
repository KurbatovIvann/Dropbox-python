import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

// The repo root has its own package.json only so that corepack picks the pinned pnpm for
// commands run from the root (`make install`, `pnpm --dir web ...`), DRO-16. Both pins must agree.
function packageManagerOf(relativePath: string): unknown {
  const path = fileURLToPath(new URL(relativePath, import.meta.url));
  const manifest = JSON.parse(readFileSync(path, "utf8")) as { packageManager?: unknown };
  return manifest.packageManager;
}

describe("pnpm pin", () => {
  it("is the same in the repo root and web/ package.json", () => {
    const web = packageManagerOf("../../package.json");
    expect(web).toMatch(/^pnpm@\d+\.\d+\.\d+$/);
    expect(packageManagerOf("../../../package.json")).toBe(web);
  });
});
