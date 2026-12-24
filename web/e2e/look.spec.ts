import { expect, test } from "@playwright/test";

// QA acceptance tests for DRO-97 (ADR-010): what a real browser must show on any build, signed out.
// The signed-in shell is covered by src/app/shell-acceptance.test.tsx.

test("the tab is called Komora and its icon loads", async ({ page, request }) => {
  await page.goto("/");
  await expect(page).toHaveTitle("Komora");

  const href = await page.locator('link[rel="icon"]').getAttribute("href");
  const icon = await request.get(href ?? "");
  expect(icon.ok()).toBe(true);
  expect(icon.headers()["content-type"]).toContain("image/svg+xml");
});

for (const { system, stored, dark } of [
  { system: "dark", stored: null, dark: true },
  { system: "light", stored: null, dark: false },
  { system: "light", stored: "dark", dark: true },
  { system: "dark", stored: "light", dark: false },
] as const) {
  test(`system ${system}, chosen ${stored ?? "nothing"}: ${dark ? "dark" : "light"} before the app starts`, async ({
    page,
  }) => {
    await page.emulateMedia({ colorScheme: system });
    if (stored) {
      await page.addInitScript((theme) => {
        localStorage.setItem("komora-theme", theme);
      }, stored);
    }
    // Without the app's scripts, only what runs before the first paint can set the theme.
    await page.route("**/*.js", (route) => route.abort());
    await page.goto("/sign-in");

    const background = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
    expect(background).toBe(dark ? "rgb(25, 19, 30)" : "rgb(255, 255, 255)");
  });
}

test("fonts load, and only from our origin", async ({ page, baseURL }) => {
  const origin = new URL(baseURL ?? "").origin;
  const fonts: string[] = [];
  page.on("request", (request) => {
    if (request.resourceType() === "font") fonts.push(new URL(request.url()).origin);
  });
  await page.goto("/sign-in");
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();
  await page.evaluate(() => document.fonts.ready);

  const loaded = await page.evaluate(() =>
    [...document.fonts].filter((f) => f.status === "loaded").map((f) => f.family),
  );
  expect(loaded.join()).toContain("Geologica Variable");
  expect(loaded.join()).toContain("Onest Variable");
  expect(fonts.length).toBeGreaterThan(0);
  expect(new Set(fonts)).toEqual(new Set([origin]));
});

for (const path of ["/sign-in", "/sign-up"]) {
  test(`${path} fits a 390 px screen with controls at least 44 px high`, async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();

    const width = await page.evaluate(() => document.documentElement.scrollWidth);
    expect(width).toBeLessThanOrEqual(390);
    for (const control of await page.locator("input, button").all()) {
      expect((await control.boundingBox())?.height).toBeGreaterThanOrEqual(44);
    }
  });
}
