import { defineConfig, devices } from "@playwright/test";

const PORT = 4173;
const baseURL = process.env.E2E_BASE_URL ?? `http://localhost:${String(PORT)}`;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  forbidOnly: Boolean(process.env.CI),
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["github"], ["html", { open: "never" }]] : "list",
  use: {
    baseURL,
    trace: "retain-on-failure",
  },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"] }, grepInvert: /@smoke-user/ },
    // The production smoke (DRO-29, `make fe-smoke`): only with the smoke user's credentials, so
    // `make e2e` never needs them and `--project=smoke` fails loudly without them. The spec
    // records its own trace after the sign-in, so the password never reaches it.
    ...(process.env.SMOKE_USER_EMAIL
      ? [
          {
            name: "smoke",
            testMatch: /smoke\.spec\.ts$/,
            use: { ...devices["Desktop Chrome"], trace: "off" as const },
          },
        ]
      : []),
  ],
  // Without E2E_BASE_URL the tests run against a local production build.
  ...(process.env.E2E_BASE_URL
    ? {}
    : {
        webServer: {
          command: `pnpm build && pnpm preview --port ${String(PORT)} --strictPort`,
          url: baseURL,
          reuseExistingServer: !process.env.CI,
          timeout: 120_000,
        },
      }),
});
