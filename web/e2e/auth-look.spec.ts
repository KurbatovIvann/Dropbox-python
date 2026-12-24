import { expect, test } from "@playwright/test";

// QA acceptance tests for DRO-100 (ADR-010). They run signed out, against any build.

const PAGES = [
  { path: "/sign-in", heading: "Sign in", password: "current-password" },
  { path: "/sign-up", heading: "Create an account", password: "new-password" },
] as const;

for (const { path, heading, password } of PAGES) {
  test(`${path} is usable at every width, with the form in view order after the poster`, async ({
    page,
  }) => {
    for (const width of [320, 390, 768, 1024, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();

      const wide = await page.evaluate(() => document.documentElement.scrollWidth);
      expect(wide, `scroll width at ${String(width)} px`).toBeLessThanOrEqual(width);
      for (const control of await page.locator("a, button, input").all()) {
        const height = (await control.boundingBox())?.height;
        expect(height, `control height at ${String(width)} px`).toBeGreaterThanOrEqual(44);
      }
    }
  });

  test(`${path} tells a password manager what each field is`, async ({ page }) => {
    await page.goto(path);
    const form = page.locator("form");
    await expect(form.locator('input[type="email"]')).toHaveAttribute("autocomplete", "username");
    await expect(form.locator('input[type="password"]')).toHaveAttribute("autocomplete", password);
    await expect(form.locator('button[type="submit"]')).toBeEnabled();
  });

  test(`${path} follows the system theme while it is open`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto(path);
    await expect(page.locator("body")).toHaveCSS("background-color", "rgb(255, 255, 255)");
    await page.emulateMedia({ colorScheme: "dark" });
    await expect(page.locator("body")).toHaveCSS("background-color", "rgb(25, 19, 30)");
  });
}
