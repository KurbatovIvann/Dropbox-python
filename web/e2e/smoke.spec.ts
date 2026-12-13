import { expect, test } from "@playwright/test";

// The app needs a session for `/` since DRO-27. This smoke runs without Neon Auth, so it checks
// that an anonymous visitor lands on the sign-in form; signing in end to end is the golden-slice
// smoke (spec "Test plan").
test("an anonymous visitor is sent to the sign-in form", async ({ page }) => {
  await page.goto("/");

  await expect(page).toHaveTitle("Dropbox-python");
  await expect(page).toHaveURL(/\/sign-in$/);
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();
  await expect(page.getByLabel("Email")).toBeVisible();
  await expect(page.getByLabel("Password")).toBeVisible();
  await expect(page.getByTestId("sign-in-submit")).toBeEnabled();
});
