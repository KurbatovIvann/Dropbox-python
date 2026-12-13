import { expect, test } from "@playwright/test";

// QA acceptance tests for DRO-27 (ADR-010) that run in a real browser against any build: the local
// production build (no Neon Auth configured) or a preview with E2E_BASE_URL (real Neon Auth). They
// avoid real accounts: signing in end to end is the golden-slice smoke (spec "Test plan").

test("an anonymous visitor who opens / lands on /sign-in without the signed-in header", async ({
  page,
}) => {
  await page.goto("/");

  await expect(page).toHaveURL(/\/sign-in$/);
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();
  await expect(page.getByTestId("header-email")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Sign out" })).toHaveCount(0);
});

test("the sign-in and sign-up forms have labelled inputs and named buttons", async ({ page }) => {
  await page.goto("/sign-in");
  const signIn = page.getByRole("form", { name: "Sign in" });
  await expect(signIn.getByRole("textbox", { name: "Email" })).toBeVisible();
  await expect(signIn.getByLabel("Password")).toHaveAttribute("type", "password");
  await expect(signIn.getByRole("button", { name: "Sign in" })).toBeEnabled();

  await page.getByRole("link", { name: "Sign up" }).click();
  await expect(page).toHaveURL(/\/sign-up$/);
  const signUp = page.getByRole("form", { name: "Sign up" });
  await expect(signUp.getByRole("textbox", { name: "Email" })).toBeVisible();
  await expect(signUp.getByLabel("Password")).toHaveAttribute("type", "password");
  await expect(signUp.getByRole("button", { name: "Sign up" })).toBeEnabled();

  await page.getByRole("link", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/sign-in$/);
});

test("wrong credentials give a readable inline error and the form stays usable", async ({
  page,
}) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto("/sign-in");

  await page.getByLabel("Email").fill("nobody-qa@example.invalid");
  await page.getByLabel("Password").fill("definitely-wrong-password");
  await page.getByRole("button", { name: "Sign in" }).click();

  const alert = page.getByRole("alert");
  await expect(alert).toBeVisible();
  await expect(alert).not.toBeEmpty();
  await expect(page).toHaveURL(/\/sign-in$/);
  await expect(page.getByRole("button", { name: "Sign in" })).toBeEnabled();
  await expect(page.getByLabel("Email")).toHaveValue("nobody-qa@example.invalid");
  expect(errors).toEqual([]);
});
