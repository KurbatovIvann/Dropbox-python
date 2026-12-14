import {
  expect,
  request as apiRequest,
  test,
  type APIRequestContext,
  type Page,
} from "@playwright/test";

// Production smoke (ADR-007 step 5, DRO-29). `deploy.sh release` runs this file with
// `make fe-smoke` against the staged deployment before `vercel promote`, and again against the
// production domain after it; a failure blocks the promote or rolls production back.
//
// The anonymous test needs nothing and also runs in `make e2e`. The signed-in test needs the
// smoke user (SMOKE_USER_EMAIL / SMOKE_USER_PASSWORD, production environment only); the
// Playwright project `smoke` exists only when they are set (playwright.config.ts).
//
// The trace of a failed run is uploaded as a workflow artifact, and the repository is public, so
// the trace must not hold secrets that outlive the run: tracing starts only after the sign-in
// (no password), the bypass secret is sent only before that (Vercel then uses its bypass cookie),
// cleanup calls go through a separate, untraced request context, and the session is signed out.

const SMOKE_PREFIX = "dbx-smoke-";
const BYPASS_SECRET = process.env.VERCEL_AUTOMATION_BYPASS_SECRET ?? "";

/** What the signed-in test leaves for cleanup. */
interface Uploaded {
  /** The bearer token the SPA sent to /api/v1, read from its own requests. */
  token: string | null;
  /** The file id from `POST /uploads`, once the API reserved it. */
  fileId: string | null;
  /** True once `complete` answered 200: only then must the delete succeed. */
  ready: boolean;
}

/** The bypass header on requests to the app's own origin only: never to Neon Auth or R2. */
async function sendBypassToApp(page: Page, origin: string): Promise<void> {
  if (!BYPASS_SECRET) return;
  await page.context().route(
    (url) => url.origin === origin,
    (route) =>
      route.fallback({
        headers: {
          ...route.request().headers(),
          "x-vercel-protection-bypass": BYPASS_SECRET,
          "x-vercel-set-bypass-cookie": "true",
        },
      }),
  );
}

/** Delete one file as the smoke user; 404 is fine only for an upload that never completed. */
async function deleteFile(api: APIRequestContext, id: string, mustExist: boolean): Promise<void> {
  const response = await api.delete(`/api/v1/files/${encodeURIComponent(id)}`);
  const ok = response.status() === 204 || (!mustExist && response.status() === 404);
  if (!ok)
    throw new Error(`cleanup: DELETE /api/v1/files/${id} answered ${String(response.status())}`);
}

/**
 * Delete the file this run uploaded, then any smoke file an earlier run left behind (its cleanup
 * failed), so the smoke user's quota never fills. Uses a request context of its own: not traced.
 */
async function cleanUp(baseURL: string, uploaded: Uploaded): Promise<void> {
  if (!uploaded.token) {
    if (uploaded.fileId) throw new Error("cleanup: an upload started but no token was captured");
    return;
  }
  const api = await apiRequest.newContext({
    baseURL,
    extraHTTPHeaders: {
      Authorization: `Bearer ${uploaded.token}`,
      ...(BYPASS_SECRET ? { "x-vercel-protection-bypass": BYPASS_SECRET } : {}),
    },
  });
  try {
    if (uploaded.fileId) await deleteFile(api, uploaded.fileId, uploaded.ready);
    const listing = await api.get("/api/v1/files");
    if (!listing.ok())
      throw new Error(`cleanup: GET /api/v1/files answered ${String(listing.status())}`);
    const { items } = (await listing.json()) as { items: { id: string; name: string }[] };
    for (const item of items) {
      if (item.name.startsWith(SMOKE_PREFIX)) await deleteFile(api, item.id, true);
    }
  } finally {
    await api.dispose();
  }
}

test("an anonymous visitor is sent to the sign-in form", async ({ page, baseURL }) => {
  await sendBypassToApp(page, new URL(baseURL ?? "").origin);
  await page.goto("/");

  await expect(page).toHaveTitle("Dropbox-python");
  await expect(page).toHaveURL(/\/sign-in$/);
  await expect(page.getByRole("heading", { level: 1, name: "Sign in" })).toBeVisible();
  await expect(page.getByLabel("Email")).toBeVisible();
  await expect(page.getByLabel("Password")).toBeVisible();
  await expect(page.getByTestId("sign-in-submit")).toBeEnabled();
});

test.describe("signed in as the smoke user", () => {
  const uploaded: Uploaded = { token: null, fileId: null, ready: false };
  let tracing = false;

  test.beforeEach(() => {
    uploaded.token = null;
    uploaded.fileId = null;
    uploaded.ready = false;
    tracing = false;
  });

  test.afterEach(async ({ page, baseURL }, testInfo) => {
    const errors: unknown[] = [];
    try {
      await cleanUp(baseURL ?? "", uploaded);
    } catch (error) {
      errors.push(error);
    }
    // Ends the Neon Auth session, so a session cookie in the trace is useless afterwards.
    const signOut = page.getByTestId("sign-out-button");
    if (await signOut.isVisible().catch(() => false)) {
      await signOut.click().catch((error: unknown) => errors.push(error));
      await expect(page)
        .toHaveURL(/\/sign-in$/)
        .catch((error: unknown) => errors.push(error));
    }
    if (tracing) {
      const failed = testInfo.status !== testInfo.expectedStatus || errors.length > 0;
      await page.context().tracing.stop(failed ? { path: testInfo.outputPath("trace.zip") } : {});
    }
    if (errors.length > 0) throw errors[0];
  });

  // Each attempt (a retry too) signs in again and uploads a new file.
  test(
    "signs in, uploads a file and sees it in My files without a reload",
    {
      tag: "@smoke-user",
    },
    async ({ page, baseURL }) => {
      const email = process.env.SMOKE_USER_EMAIL ?? "";
      const password = process.env.SMOKE_USER_PASSWORD ?? "";
      // A boolean, so a failure never prints either value.
      expect(Boolean(email && password), "SMOKE_USER_EMAIL and SMOKE_USER_PASSWORD are set").toBe(
        true,
      );
      const origin = new URL(baseURL ?? "").origin;

      // The SPA's own bearer token, for cleanup through the API.
      page.on("request", (req) => {
        if (new URL(req.url()).origin !== origin || !req.url().includes("/api/v1/")) return;
        void req.headerValue("authorization").then((value) => {
          if (value?.startsWith("Bearer ")) uploaded.token = value.slice("Bearer ".length);
        });
      });

      // ---- sign in (untraced: the password and the bypass secret never reach the trace)
      await sendBypassToApp(page, origin);
      await page.goto("/sign-in");
      await page.getByLabel("Email").fill(email);
      await page.getByLabel("Password").fill(password);
      await page.getByTestId("sign-in-submit").click();
      await expect(page.getByTestId("header-email")).toBeVisible({ timeout: 20_000 });
      await expect(page.getByRole("heading", { level: 1, name: "My files" })).toBeVisible();
      await expect(page.getByTestId("files-skeleton")).toHaveCount(0, { timeout: 20_000 });
      await expect(page.getByTestId("files-error")).toHaveCount(0);
      await page.context().unrouteAll({ behavior: "wait" });
      await page.context().tracing.start({ screenshots: true, snapshots: true });
      tracing = true;

      // ---- upload through the Upload button, with progress, and see the row appear
      let navigations = 0;
      page.on("framenavigated", (frame) => {
        if (frame === page.mainFrame()) navigations += 1;
      });
      const name = `${SMOKE_PREFIX}${new Date().toISOString().replace(/[:.]/g, "-")}-${Math.random().toString(36).slice(2, 8)}.txt`;
      const body = Buffer.from(`Dropbox-python production smoke ${name}\n`);

      // Hold the reservation until the progress bar has been seen: a tiny file finishes too fast.
      let releaseReservation: (() => void) | undefined;
      const reservationHeld = new Promise<void>((resolve) => {
        releaseReservation = resolve;
      });
      const reservation = `${origin}/api/v1/uploads`;
      await page.route(
        (url) => url.href === reservation,
        async (route) => {
          await reservationHeld;
          await route.fallback();
        },
      );
      const reserved = page.waitForResponse(
        (r) => r.url() === reservation && r.request().method() === "POST",
      );
      const completed = page.waitForResponse(
        (r) =>
          /\/api\/v1\/uploads\/[^/]+\/complete$/.test(r.url()) && r.request().method() === "POST",
      );

      const chooser = page.waitForEvent("filechooser");
      await page.getByTestId("upload-button").click();
      await (await chooser).setFiles({ name, mimeType: "text/plain", buffer: body });

      await expect(page.getByRole("progressbar", { name: `Uploading ${name}` })).toBeVisible();
      releaseReservation?.();

      const ticket = await reserved;
      expect(ticket.status(), "POST /api/v1/uploads").toBe(201);
      uploaded.fileId = ((await ticket.json()) as { file_id: string }).file_id;
      await page.unrouteAll({ behavior: "wait" });

      const complete = await completed;
      expect(complete.status(), "POST /api/v1/uploads/{id}/complete").toBe(200);
      uploaded.ready = true;

      const entry = page.getByTestId("upload-entry").filter({ hasText: name });
      await expect(entry).toHaveAttribute("data-status", "done");
      await expect(entry.getByRole("status")).toHaveText("Uploaded");
      const row = page.getByTestId("file-row").filter({ hasText: name });
      await expect(row).toHaveCount(1);
      await expect(row).toContainText(`${String(body.length)} B`);
      expect(navigations, "the page must not reload").toBe(0);
    },
  );
});
