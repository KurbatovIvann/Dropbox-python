import { expect, test } from "@playwright/test";

test("home page renders and responds to a click", async ({ page }) => {
  await page.goto("/");

  await expect(page).toHaveTitle("Dropbox-python");
  await expect(page.getByRole("heading", { level: 1, name: "Dropbox-python" })).toBeVisible();

  const button = page.getByTestId("home-hello-button");
  await button.click();
  await expect(button).toHaveText("Hello × 1");
});
