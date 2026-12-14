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
    // The signed-in production smoke (DRO-29, `make fe-smoke-user`): only with the smoke user's
    // credentials, so `make e2e` never needs them and `--project=smoke-user` fails loudly without
    // them. No trace, screenshot or video: the repository is public and they would hold the smoke
    // user's email and tokens.
    ...(process.env.SMOKE_USER_EMAIL
      ? [
          {
            name: "smoke-user",
            testMatch: /smoke\.spec\.ts$/,
            grep: /@smoke-user/,
            use: {
              ...devices["Desktop Chrome"],
              trace: "off" as const,
              screenshot: "off" as const,
              video: "off" as const,
            },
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
